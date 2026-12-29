# Viva notes

Likely questions with short answers and the place in the code. Taeen prepares part 2, Sara part 3,
and **both** prepare part 1. The gate checks that every file and function named here exists.

## 1. For both: protocol, requirements, the idea

**1. What does the system do, in two sentences?**
A laptop cuts a heavy job (an image filter or a matrix multiplication) into pieces and sends them to nearby phones and laptops, choosing each
device by speed, reliability and energy. If a device fails or lies, the work is redone elsewhere and
the output is still correct. → `mdc/coordinator/coordinator.py:Coordinator.run_job`

**2. Why a length prefix?**
TCP delivers a stream of bytes, not messages: one send can arrive in pieces, or two sends together.
The prefix says exactly how many bytes belong to this message. It is also checked before memory is
reserved, so a false "4 GB" is refused after 12 bytes. → `mdc/common/protocol.py:read_frame`

**3. How do you handle five clients at once?**
One event loop with one task per connection. A task waiting for its socket gives way to the others.
Heavy computing runs in threads or on the workers, so it never stops the loop.
→ `mdc/coordinator/server.py:Server._handle`, `mdc/worker/executor.py:TaskExecutor.run`

**4. Why not one thread per client?**
It would work, but every shared structure would need locks. With one loop, code between two `await`s
cannot be interrupted, so most of the bookkeeping needs none. → `docs/ARCHITECTURE.md`

**5. Is `asyncio` not a networking framework?**
It is in the standard library and gives a non-blocking socket. Framing, messages, heartbeats, HTTP
and WebSocket are ours. → `mdc/coordinator/beacon.py:BeaconSender._open`

**6. How does a worker find the coordinator?**
The coordinator sends a small UDP packet every second. The worker takes the address only if the
fingerprint in it matches its own join file. If nothing is heard, it uses the address given on the
command line or in the join file. → `mdc/worker/worker.py:Worker._resolve_target`

**7. What happens in the handshake?**
TLS first. Then the coordinator sends a random number, the worker answers with a keyed hash over it,
and the coordinator proves in return that it knows the same secret. Nobody sends the secret itself.
→ `mdc/coordinator/server.py:Server._handshake`, `mdc/common/auth.py:worker_auth`

**8. What exactly is TESAR, and which parts are from the paper?**
From the paper: the problem and the idea, choosing a device by trading speed-up against reliability
from reputation, with an energy limit, weighted by α and written as a MILP. Our own: the fast online
rule, `−ln R` instead of a sum of reputations, the failure rate, chunking, replication and
verification. The paper solves the MILP itself; we use one offline, to check how good our fast rule
is. We also compared the two formulas on 25 saved jobs: at equal speed they are equally reliable. So our
contribution is the running system, not a better formula. → `docs/TESAR_ALIGNMENT.md`

**9. Which reliability mechanisms are there?**
Heartbeats, a timeout per attempt, retries, reconnects, checksums, replicas, re-checking and a local
fallback. → table R5 in `docs/REQUIREMENTS_COMPLIANCE.md`

**10. How do you know the output is correct?**
The coordinator also computes the job by itself as a reference and compares every pixel. That is for
evaluation; in real use you would not compute it twice. → `mdc/coordinator/assembler.py:Assembler`

## 2. Taeen: phases 0–7

**11. What happens if a worker disappears in the middle of a task?**
If the connection breaks, at once: state `DEAD`, its tasks go back to the queue. If it is only silent:
`SUSPECT` after 3 s, `DEAD` after 6 s. → `mdc/coordinator/failure_detector.py:FailureDetector.check`,
`mdc/coordinator/dispatcher.py:Dispatcher.on_disconnect`

**12. And if it stays connected but never answers?**
Every attempt has its own time limit, three times the prediction plus two seconds, at least three
seconds. → `mdc/coordinator/dispatcher.py:Dispatcher.sweep_timeouts`

**13. What if a late result still arrives?**
It is used only if the task is still open. A task is never completed twice, because each execution
has its own attempt number. → `mdc/coordinator/dispatcher.py:Dispatcher.on_result`

**14. Why certificate pinning instead of a certificate authority?**
There is no authority for a laptop in a classroom. The join file carries the fingerprint of the exact
certificate, so only that laptop is accepted. That is stricter than trusting an authority.
→ `mdc/common/tls.py:check_pin`

**15. Can someone record a login and replay it?**
No. Every connection has new random numbers and the answer depends on them.
→ `mdc/common/auth.py:make_nonce`, `mdc/common/auth.py:verify_worker_auth`

**16. Why do tiles have a border?**
Blurring needs neighbouring pixels. Each tile is sent with enough extra pixels that its result
equals the same area of the whole image. → `mdc/tasks/tiling.py:TileGrid.chunk_input`

**17. How are round-trip time and bandwidth measured?**
Only with the coordinator's own clock: it notes when it sent a ping or a test block and when the
answer came. A worker cannot make itself look faster by sending false times.
→ `mdc/coordinator/netestimator.py:NetEstimator`

**18. Why send several tiles in one message?**
Each message costs a round trip. The number adapts to the device: about two seconds of work, fewer
for unreliable ones. In experiment E4 that halved the time at 80 ms delay.
→ `mdc/coordinator/chunking.py:choose_chunk_tiles`

**19. How is reputation computed?**
Successes divided by successes plus failures, starting at one each, so 0.5. Old events fade by 2 % per
new one, and a wrong result counts five times. → `mdc/coordinator/reputation.py:Reputation.rep`

**20. How is λ estimated?**
We track the share of failed attempts `p` and their usual length `T`. A constant failure rate gives
`p = 1 − e^(−λT)`; solved for λ: `−ln(1 − p) / T`. Until three attempts we use a default.
→ `mdc/coordinator/reputation.py:Reputation.failure_rate`

## 3. Sara: phases 8–14

**21. How does TESAR choose a device?**
For each device it adds `α · speed cost + (1 − α) · κ · reliability cost` per tile and takes the
lowest. Speed cost is the predicted time relative to the laptop; κ = 10 brings both to a similar size.
→ `mdc/coordinator/policies/tesar.py:tesar_cost`

**22. Why −ln R?**
All tiles must succeed, so reliabilities multiply. The logarithm turns the product into a sum, which
can be added to time costs and keeps the exact optimization linear.
→ `mdc/coordinator/policies/tesar.py:tesar_cost`, `docs/TESAR_ALIGNMENT.md`

**23. Why send copies?**
If the chosen device is below 90 % reliability, the same tiles go to up to two more until the chance
that one succeeds is 90 %. The first result wins.
→ `mdc/coordinator/policies/tesar.py:TesarPolicy.replicas`

**24. Why was TESAR not the fastest in your experiments?**
In E1 it took 14.5 s, the simpler policies about 11 s. New devices start at reputation 0.5, so at first
almost everything is sent more than once. Sending fewer copies (E8) was faster when little went wrong, but
three times slower when 20 % of the tasks got lost, so we kept them. Remembering devices worked (E9): with
unreliable but known devices TESAR took 3.8 s, `round_robin` 4.2 s, `fastest` 4.3 s. With perfectly
reliable devices `round_robin` still wins.
→ `docs/results/README.md`, `docs/DEMO_SCRIPT.md`

**25. Did you find the trade-off the paper describes?**
Only partly. Without copies, pure speed had 5.0 failed attempts per job, pure reliability 3.0. A gain
in speed we could not show. Reasons: emulated devices on one laptop and only five runs per point.
The paper found the best time at α = 0.6; its α and ours are on different scales.
→ `docs/results/README.md`

**26. How is a dishonest worker detected?**
The laptop recomputes the first three results of every new device and then a random sample. After one wrong
result it checks everything from that device, also what it already delivered. Two wrong results mean
quarantine, and everything unchecked from it is redone.
→ `mdc/coordinator/verifier.py:Verifier.on_accepted`, `mdc/coordinator/verifier.py:Verifier.quarantine`

**27. Can a wrong result still get through?**
Yes, if no lie is noticed. By default a trusted device is checked about 1 time in 20. With two unknown cheaters
among six, 3 of 20 jobs were correct; checking half of the results gave 20 of 20. **Check every result** leaves
nothing unchecked, but then the laptop repeats all the work and the job takes as long as on the laptop alone. → `mdc/coordinator/verifier.py:Verifier.probability`

**28. What if two cheaters agree with each other?**
Agreement counts only from a device with reputation 0.9 or more of which the laptop itself has
confirmed at least 10 results. Otherwise the laptop decides. → `mdc/coordinator/verifier.py:Verifier.vouches`

**29. Why is the energy budget per job?**
Lending a phone should have a clear price: at most 5 % of its battery for one job, fixed when the job
first sees it, so the limit does not move while the battery drains. No limit while charging.
→ `mdc/coordinator/energy.py:budget_for`

**30. Where is the HTTP request parsed?**
In our own parser: it reads up to a size limit, splits the request line and headers, and refuses
duplicates and unknown versions. → `mdc/dashboard/httpserver.py:parse_head`

**31. How does the WebSocket handshake work?**
The browser sends a random key. We append a fixed text from the standard (RFC 6455), hash it with
SHA-1 and send it back with status 101. It shows that we speak WebSocket; it is not a security check.
→ `mdc/dashboard/websocket.py:accept_key`

**32. How is the dashboard protected?**
Login token, session cookie, a second token for every action against forged requests, checks of
`Host` and `Origin`, and by default it is reachable only from the laptop itself.
→ `mdc/dashboard/auth.py:OriginPolicy`, `mdc/dashboard/auth.py:csrf_matches`

**33. What is the MILP for?**
It computes the best possible assignment for a saved situation. Live, devices slow down, fail and leave
while the job runs, so such a plan is soon out of date. In E7 our fast
rule was optimal or nearly so at both ends of α and typically 5–40 % worse in between.
→ `mdc/coordinator/policies/milp_offline.py:solve_milp`

**34. How do you test failures?**
Real worker processes that crash, freeze, drop or lie. The soak test runs 40 such jobs in a row and
checks every output, memory, open files and leftover processes. → `tests/test_soak.py`

**35. Why multiply matrices without a fast maths library?**
To have a second heavy task that needs no picture. An optimised library would multiply these matrices
faster on the laptop alone, so we do not claim a gain there. The workers use exact integer arithmetic,
so all devices return the same bytes; the final check uses the library, as an independent method.

**36. What would you do next?**
Measure with real phones, choose better starting values for devices never seen before, and check more often
when more is at stake. → "Future work" in `PROGRESS.md`

**37. Does the system remember devices after a restart?**
Yes: reputation, strikes and quarantine are in a private file. The first results of every device are still
checked again, so a good past cannot be abused. With two cheaters among six, 78 % of the jobs after a
restart were correct with this memory and 69 % without, for half the checks. → `mdc/coordinator/trust.py:TrustHistory`
