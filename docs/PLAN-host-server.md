# Plan — serving Wikimatica on the home LAN

Roadmap item 22. The goal is to use the app from a phone, and from other
machines on the same network, with a switch in the UI that decides whether that
is allowed. This is deliberately the cheap version: it defends against the one
attack that does not require standing on the network, it leans on machinery the
app already has, and it accepts a named list of risks rather than building its
way out of them.

Nothing here touches the model backend. Ollama stays on `127.0.0.1` because it
runs on the same machine as the server; only the web tier moves.

## 1. What the switch does

A setting, `lan_host`, default off, stored through `db.set_setting`. `run.py`
reads it at startup and binds `0.0.0.0` or `127.0.0.1` accordingly. Off means
genuinely not listening, not listening-and-refusing (his ruling — a port that
answers at all is a different posture from one that is not there).

That choice costs a restart to flip, which is handled rather than hidden:

- The toggle route always saves the setting. The setting is the durable thing.
- If `SELECT COUNT(*) FROM runs WHERE status='running'` is non-zero, the restart
  is refused and the card says the switch applies at next launch. A scan must
  never die because someone flipped a networking option.
- If nothing is running, the card offers "restart now", which spawns
  `scripts/restart.ps1` detached and exits.

`restart.ps1` is a sibling of `apply_update.ps1`, not an addition to it: wait for
the port to free, run `start.bat`, poll until the app answers. That file's own
header warns against complicating its sequencing and it is right to.

Because the setting persists, the restart is paid once. Turning LAN hosting on
is a thing done once, not every session.

## 2. The threat that actually matters

The weak argument for locking this down is a stranger on the wifi. On a home
network that is a guest who would have to be both malicious and curious enough
to port-scan, and it is not on its own a reason to build anything.

The argument that holds is DNS rebinding, and it does not require anyone to be
on the network at all. A page loaded on any device there — phone or desktop —
can have its domain re-resolve to a private address after a short TTL, at which
point the page is making same-origin requests to Wikimatica from inside the
network and can read the responses. Every guard of the form "you would have to
know the world name" falls, because the attacker reads the name first.

The defence is a Host header allowlist, and it works because the browser sends
the attacker's domain in the Host header while believing that is who it is
talking to.

Starlette's `TrustedHostMiddleware` is not used. It patterns only on `*.`
subdomain suffixes, so it cannot express "any private-range address" and would
force pinning a single IP that breaks on the next DHCP lease. The app gets its
own middleware of about twenty lines instead: accept `localhost`, `127.0.0.1`,
the machine hostname, and IP literals inside the private ranges; refuse
everything else with a real page rather than a bare 400.

## 3. The gate

Three layers, in order, and only the first is about security in the usual sense.
The other two decide what a visitor may do.

**Host allowlist.** As above. Applies always; when the switch is off it is a
no-op, because nothing else can reach the port.

**Method.** Every state change in this app goes through a POST. This was
verified rather than assumed: all seventy GET handlers were parsed and checked
for writes, and exactly one mutates anything — `GET /toggle_reader`, which sets
a display cookie and changes nothing but the visitor's own view. So the rule is
"POST needs the cookie", with no route enumeration, no per-route decorators, and
no drift as routes are added. A POST written next year is covered the day it is
written.

**Carve-outs.** Method alone is not sufficient, and each exception below comes
from a measurement rather than a guess.

- `GET /world/{id}/search?ask=` calls `ask.ask()`, which is a model call. It is
  the one route that spends time and money from a GET, and an unauthenticated
  visitor could loop it. The `ask` parameter requires the cookie; plain search
  does not.
- `GET /settings` renders the API key as a form value. `type="password"` masks
  it on screen and not in the page source, so View Source hands the key over.
  Requires the cookie.
- `GET /backup.zip` does not alter the record but serves the entire database.
  "View the wiki" does not mean "take a copy of everything". Requires the
  cookie.
- `GET /toggle_reader` is explicitly allowed without it.

The remaining sensitive GETs are to be swept for during the build rather than
guessed at here. The list is expected to be small — of the order of half a
dozen, not the full seventy.

## 4. The credential

Read-only by default; a password unlocks editing. Localhost is always trusted
and never prompted, because that is the author at the machine.

- Password hashed with `hashlib.scrypt`, salt stored beside it. Standard
  library, no new dependency, and the password itself is never stored.
- The cookie is an `hmac`-signed token carrying an expiry, signed with a secret
  generated once into settings. `HttpOnly`, `SameSite=Strict`, long max-age so a
  phone stays logged in between visits.
- Rotating that secret logs every device out. Without sessions that is the only
  revocation available, and it is worth a button.

The password crosses the network in the clear over plain HTTP. On a home LAN
that is accepted rather than overlooked; TLS is out of scope along with internet
exposure.

## 5. Reader mode is the read-only face

The app already has the presentation half of this and it should not be rebuilt.
`body.reader-mode .edit-ui { display:none !important; }` at `base.html:397` is
the entire hiding mechanism; `readerlinks()` shrinks the sidebar to wiki pages;
an `it.reader` flag filters even the command palette. `.edit-ui` appears in the
nine wiki-facing templates, which is the correct coverage — the other forty-five
are authoring pages that reader mode handles by not linking to them.

Two changes make it serve here:

- `web.py:443` becomes `reader_mode = cookie or not can_edit`. Today it reads a
  cookie the visitor sets themselves, which makes it a preference rather than a
  state anyone else can impose.
- The "exit reader view" pill at `base.html:939` hides when `can_edit` is false,
  so that it is not a button that lies.

Note what this is and is not. Reader mode is a costume. Hiding a control with
CSS does not stop the POST behind it, and hiding a page from the navigation does
not stop anyone typing its path. The middleware is the lock; reader mode is what
makes the locked app pleasant to look at rather than a wall of refusals.

## 6. Accepted trade-offs

Recorded because they are choices, not oversights.

**Anyone who has the password can do anything, including in the queue.** His
ruling, 2026-08-31: getting into the queue and changing things is not the worst
outcome, and is an acceptable trade for ease of implementation. The gate is
coarse by design — it separates read from write, not cheap-write from
expensive-write. Concretely: a logged-in visitor can approve, reject and edit
records, and a wrong approval is cheap to reverse where an unwanted scan run is
not. Hence the carve-out for `?ask=` in section 3, which is the one place a GET
could spend real time.

**Nothing records who did what.** There is no author column anywhere in the
record, so an approval from a friend's laptop is indistinguishable from one made
at the machine. The password narrows the set of people this covers from
"everyone on the wifi" to "everyone given the password", which is a materially
different thing to have no log of, but it is not attribution. Stamping the
requesting IP on writes is cheap and available, and stays out of scope until
asked for, because it touches the record schema.

**`web.reveal()` gets a local-only guard.** It opens a folder in the desktop
file manager, and its docstring at `web.py:535` rests explicitly on the app
being localhost-only. A visitor clicking it would pop a window on the author's
own PC. The guard ships with this, and that docstring changes with it, because
leaving it as written would make the comment untrue.

## 7. The phone pass

Better placed than expected. `review_next.html` — the queue, the screen most
worth having on a phone — already uses container queries down to `34rem` and
collapses to a single column there, deliberately and with a comment saying why.
`queue_all.html`'s four-column grid is the likely casualty at 390px.

So this phase is: open the real screens at phone width, produce the list of what
breaks, fix that list. No redesign, and no estimate until the list exists.

## 8. How this gets tested

`DB_PATH` and `db_next.DB_PATH` set to a temp directory before the app is
imported, as everywhere else in the suite.

- Host allowlist: an attacker Host is refused, a private-range IP is accepted,
  localhost is accepted.
- The setting decides the bind host.
- A restart is refused while a run is `running`, and the setting still saves.
- `reveal()` is refused for a non-local request.
- POST without the cookie is refused; POST from localhost is not.
- Each carve-out: `?ask=` refused without the cookie, plain search allowed;
  `/settings` and `/backup.zip` refused; `/toggle_reader` allowed.
- A tampered cookie is rejected, and rotating the secret invalidates a
  previously valid one.

## 9. Decisions made (2026-08-31)

- The switch persists across restarts. It is not manual-only, not idle-timed,
  and not tied to whether a run is going.
- Off means genuinely not listening, and the restart cost that implies is
  accepted.
- Read-only by default for the network, with a password for editing. Localhost
  is always trusted.
- Expensive runs are gated deliberately; queue writes by a logged-in visitor are
  accepted (section 6).
- Internet exposure and TLS are out of scope. The Host allowlist is what
  enforces that, rather than a line in a document.

## 10. Suggested passes

1. Setting, bind, LAN address detection, the firewall rule and its detection.
2. Host middleware, and the `reveal()` guard.
3. `restart.ps1`, the toggle route, the run-in-progress refusal.
4. Password, cookie, the method gate and the carve-outs.
5. Reader mode forced for un-authenticated visitors, and the pill.
6. The phone pass, once the list from section 7 exists.

Passes 1 to 3 are roughly an afternoon; 4 and 5 about three to four hours on
top; 6 is unestimated on purpose.
