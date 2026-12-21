"""TESAR-Live: reliability-aware compute offloading in a mobile device cloud.

The coordinator (``mdc.coordinator``) offloads tiles of a compute-intensive
image job to donor devices (``mdc.worker``) over real TCP/TLS sockets, choosing
devices by trading execution speed-up against reliability under energy limits
(the TESAR idea of Saha et al., 2019).
"""

__version__ = "1.0.0"
