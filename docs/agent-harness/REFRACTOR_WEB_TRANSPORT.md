# Phase 4: Web transport compatibility contract

- The service routes diagnostic HTTP through a WSGI application and a bounded
  Waitress worker dispatcher. The existing AWQM TLS ingress keeps ownership of
  source CIDR admission, certificate lifetime, the request-line/header budget,
  monotonic connection deadline, duplicate raw headers and the socket peer.
  This deliberately does not expose a separate plaintext listener or accept
  externally supplied forwarding/identity headers. A standalone
  `waitress.create_server` socket is not the default service transport.
- The TLS adapter reads a bounded POST body before dispatch, does not schedule
  an expired request, and retains the prior route authorization and CSRF checks.
  `RestrictedTLS(..., use_waitress=False)` is the rollback adapter for worker
  dispatch, not a switch to weaker authentication or transport policy.
- The diagnostic browser uses same-origin HTTPS EventSource at
  `/api/events/updates`. The stream sends only publication revision and
  availability, with an SSE retry hint of 3000 ms and a short keepalive comment.
  It cannot call device commands or touch session idle age. Keepalive comments
  also let TLS detect an abandoned tab promptly. WSS compatibility shares the
  same session slot and global ten-connection limit; monitoring still falls
  back to HTTPS polling if notifications are unavailable.
- On shutdown, stop TLS admission, signal event streams to close, drain bounded
  requests and stop the Waitress dispatcher. Queued operations that already
  exceeded their independent HTTP admission budget never run.
- Protect validation: use an isolated certificate and synthetic sessions.
  Browser tests use actual Chromium CDP EventSource messages, not scripted
  stand-in messages. Windows Chrome/Edge and actual WLC/AAA are separate gates.
