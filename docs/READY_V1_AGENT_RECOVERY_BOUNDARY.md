# Cooperative agent recovery boundary

A task must still be RUNNING before each trusted adapter call and after
a callback returns. If recovery has marked the task failed, do not invoke
subsequent adapters or overwrite the recovery terminal record. Invalid
returned JSON is checked outside the retry loop, so successful callbacks
with malformed output are not automatically called again. Retry-safe
exceptions still retain the configured bounded retry policy. Inbox and
event JSON uses the strict existing decoder; invalid inbox data is not
consumed. Five fabricated regression cases. This does not forcibly stop
an already-running callback or eliminate the race between a state check
and actual invocation. External side effects and multiprocess worker
ownership remain outside the guarantee. Explicit recovery should only be
used after stopping workers. No agent or trading authority increased.
Exact-head CI required.
