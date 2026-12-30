# Security policy

TESAR-Live is a research prototype for local networks. This page lists what it protects, what it
cannot protect, and how to report a problem. The full design is in `docs/SECURITY_DESIGN.md`.

## What is protected

- **Traffic:** TLS on every worker connection; a worker accepts only the exact certificate named in
  its join file.
- **Identity:** each device has its own secret, and both sides prove that they know it. Devices are
  added only by the operator and can be revoked at any time.
- **Input:** every message is checked against sizes, types and limits before it is used.
- **Availability:** limits per connection and address, timeouts, and temporary bans.
- **Lent devices:** a worker runs only the built-in image tasks, opens no port, and stops at a low
  battery level.
- **Dashboard:** reachable only from the laptop itself by default; login, sessions and protection
  against forged requests.

## Residual risks

1. An enrolled, compromised device can still waste time (slow responses). With a low verification
   probability a wrong result can occasionally survive. This is measured in experiment E5: with the
   default setting and two dishonest devices among six that nobody knew yet, only 3 of 20 jobs were
   correct; checking half of the results gave 20 of 20. `verification.check_all=true` leaves nothing
   unchecked, but is as slow as not sharing the work.
2. Device secrets are stored readable by the coordinator's OS user; anyone with that account controls
   the system.
3. Trust depends on keeping join codes confidential while they are transferred.
4. Workers necessarily see the image tiles they process: do not offload sensitive images to devices
   you do not trust.
5. Radio-level jamming or deauthentication attacks on Wi-Fi cannot be prevented by software.
6. The system has not had an independent security review. Treat it as a well-defended research
   prototype and get a review before any real deployment.

## Safe use

- Never send a join file by chat, email or HTTP. Use the QR code or USB, and revoke lost devices:
  `python -m mdc.cli revoke --name <device>`.
- Leave `security.lab_mode` off outside tests; it allows fault injection.
- Do not commit or share the state directory (`~/.mdc`).

## Reporting a problem

Please do not open a public issue for a vulnerability. Contact the repository owner privately on
GitHub (if "Report a vulnerability" is available under the repository's **Security** tab, use that).
Describe the version (commit), the steps and the effect, and leave out join codes, keys and tokens.
Only the latest version on `main` is supported.
