"""Runs, token history, and the call logs (what was actually sent to Claude)."""
import json

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from .. import budget, runner
from ..ai import LOG_DIR as CALL_LOG_DIR
from ..web import db_conn, get_or_404, render

router = APIRouter()


@router.get("/world/{world_id}/runs/{run_id}", response_class=HTMLResponse)
def run_detail(request: Request, world_id: int, run_id: int):
    with db_conn() as con:
        world = get_or_404(con.execute(
            "SELECT * FROM worlds WHERE id=?", (world_id,)).fetchone(), "world")
        r = get_or_404(con.execute(
            "SELECT * FROM runs WHERE id=?", (run_id,)).fetchone(), "run")
        run = {**dict(r), "detail": json.loads(r["detail"]) if r["detail"] else {}}
        events = [{**dict(e), "stats": json.loads(e["stats"] or "{}")}
                  for e in con.execute(
            "SELECT * FROM run_events WHERE run_id=? ORDER BY id", (run_id,)).fetchall()]
        totals = {
            "input": sum(e["input_tokens"] for e in events),
            "output": sum(e["output_tokens"] for e in events),
            "seconds": sum(e["seconds"] or 0 for e in events),
            "entities": sum(e["stats"].get("new_entities", 0) for e in events),
            "facts": sum(e["stats"].get("facts", 0) for e in events),
        }
    return render(request, "run_detail.html", world=dict(world), run=run,
                  events=events, totals=totals)


@router.get("/world/{world_id}/runs/{run_id}/status.json")
def run_status(world_id: int, run_id: int):
    with db_conn() as con:
        r = con.execute("SELECT status, detail FROM runs WHERE id=?", (run_id,)).fetchone()
    if not r:
        return JSONResponse({"error": "no such run"}, status_code=404)
    return JSONResponse({"status": r["status"],
                         "detail": json.loads(r["detail"]) if r["detail"] else {}})


@router.post("/world/{world_id}/runs/{run_id}/stop")
def stop_run(world_id: int, run_id: int):
    runner.stop_run(run_id)
    return RedirectResponse(f"/world/{world_id}/runs", status_code=303)


@router.get("/world/{world_id}/runs", response_class=HTMLResponse)
def runs_view(request: Request, world_id: int, all: int = 0):
    with db_conn() as con:
        world = get_or_404(con.execute(
            "SELECT * FROM worlds WHERE id=?", (world_id,)).fetchone(), "world")
        where, params = ("", []) if all else ("WHERE r.world_id=?", [world_id])
        runs = []
        for r in con.execute(
            f"SELECT r.*, w.name AS world_name FROM runs r "
            f"LEFT JOIN worlds w ON r.world_id=w.id {where} "
            "ORDER BY r.id DESC LIMIT 50", params).fetchall():
            detail = json.loads(r["detail"]) if r["detail"] else {}
            spend = con.execute(
                "SELECT COALESCE(SUM(input_tokens),0) AS i, COALESCE(SUM(output_tokens),0) AS o "
                "FROM token_log WHERE run_id=?", (r["id"],)).fetchone()
            runs.append({**dict(r), "detail": detail, "tokens_in": spend["i"],
                         "tokens_out": spend["o"]})
        hist = budget.history(con)
    return render(request, "runs.html", world=dict(world), runs=runs, hist=hist,
                  all_worlds=bool(all))


@router.get("/logs", response_class=HTMLResponse)
def call_logs(request: Request):
    files = []
    if CALL_LOG_DIR.is_dir():
        for p in sorted(CALL_LOG_DIR.glob("*.json"), reverse=True)[:100]:
            files.append({"name": p.name, "size_kb": p.stat().st_size // 1024})
    return render(request, "logs.html", files=files, entry=None)


@router.get("/logs/{name}", response_class=HTMLResponse)
def call_log_view(request: Request, name: str):
    path = (CALL_LOG_DIR / name).resolve()
    if path.parent != CALL_LOG_DIR.resolve() or not path.is_file():
        return HTMLResponse("<p>Not found.</p>", status_code=404)
    entry = json.loads(path.read_text(encoding="utf-8"))
    if "response" not in entry:
        # Legacy pre-provider record: {model, prompt, stdout, stderr} with
        # the CLI's JSON payload still inside stdout.
        stdout = entry.get("stdout", "")
        try:
            payload = json.loads(stdout)
            entry["response"] = payload.get("result", "")
            entry["usage"] = payload.get("usage", {})
        except json.JSONDecodeError:
            entry["response"] = stdout
            entry["usage"] = {}
    return render(request, "logs.html", files=[], entry=entry, entry_name=name)
