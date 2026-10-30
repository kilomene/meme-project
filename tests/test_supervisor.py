"""Resident supervisor — restart policy, storm guard, death handling.
Loads scripts/supervisor as a module; spawns nothing real."""

import importlib.util
import os
import sys

_PATH = os.path.join(os.path.dirname(__file__), "..", "scripts",
                     "supervisor")
_spec = importlib.util.spec_from_loader("supervisor_mod",
                                        loader=None)
S = importlib.util.module_from_spec(_spec)
S.__dict__["__file__"] = _PATH
with open(_PATH) as f:
    exec(compile(f.read(), _PATH, "exec"), S.__dict__)

FAILS = []


def check(name, cond):
    print(("PASS " if cond else "FAIL ") + name)
    if not cond:
        FAILS.append(name)


# roster sanity: every daemon the watchdog used to guard is present
names = {s.name for s in S.ROSTER}
for want in ("launch_scanner", "degen-feed",
             "ceo-trader", "mirror-exits", "realtime-sync",
             "locked-liq-scan", "challenge-trader", "momentum-trader",
             "watcher-trader", "grad-select-trader",
             "tranche-trader",
             "watcher-v2-trader", "moon-trader",
             "smart-select-trader",
             "degen-peak-tracker"):
    check("sup: roster has %s" % want, want in names)
check("sup: roster size 26", len(S.ROSTER) == 26)

# backoff ladder: 1,2,5,15,60,60...
p = S.RestartPolicy()
seq = [p.delay() for _ in range(6)]
check("sup: ladder sequence", seq == [1.0, 2.0, 5.0, 15.0, 60.0, 60.0])
p.note_stable()
check("sup: stable resets ladder", p.delay() == 1.0)

# storm guard: 6 starts inside the window -> hold
p2 = S.RestartPolicy()
t = 1000.0
for i in range(6):
    p2.note_start(t + i * 10)
check("sup: storm hold set", p2.in_hold(t + 60))
check("sup: not allowed during hold", not p2.allowed(t + 60))
check("sup: allowed after hold", p2.allowed(t + 60 + S.STORM_HOLD_S + 1))
# starts spread beyond the window do not storm
p3 = S.RestartPolicy()
for i in range(6):
    p3.note_start(1000.0 + i * (S.STORM_WINDOW_S + 1))
check("sup: spread starts no storm", not p3.in_hold(9000.0))

# daemon death handling: short run -> backoff restart scheduled
spec = S.Spec("dummy", ["python3", "scripts/nope"], "scripts/nope")
d = S.Daemon(spec)
d.state = "running"
d.started_at = 100.0
d.on_death(105.0, 1)
check("sup: death -> backoff", d.state == "backoff")
check("sup: restart scheduled at +1s", d.restart_at == 106.0)
check("sup: restart counted", d.restarts == 1)
check("sup: exit recorded", d.last_exit == 1)

# long stable run resets the ladder before scheduling
d2 = S.Daemon(spec)
d2.policy.ladder_idx = 3
d2.state = "running"
d2.started_at = 0.0
d2.on_death(S.STABLE_S + 10.0, 0)
check("sup: stable run resets ladder", d2.restart_at == S.STABLE_S + 11.0)

# adopted death converts to a scheduled spawn
d3 = S.Daemon(spec)
d3.adopt(4242, 50.0)
check("sup: adopt state", d3.state == "adopted" and d3.pid == 4242)
d3.on_death(55.0, "gone")
check("sup: adopted death -> backoff", d3.state == "backoff")

# state dict shape
sup = S.Supervisor(roster=[spec])
sd = sup.state_dict(1000.0)
check("sup: state has ts + daemons",
      sd["ts"] == 1000.0 and "dummy" in sd["daemons"])

print()
if FAILS:
    print("FAILURES:", FAILS)
    sys.exit(1)
print("ALL SUPERVISOR TESTS PASSED")
