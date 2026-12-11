# Review context

The oracle IP filter limits DNS resolution to four concurrent lookups and keeps
in-flight lookups across update cycles. A timeout stops waiting for a lookup but
cannot interrupt the underlying `gethostbyname_ex` thread. Four slow lookups can
therefore delay resolution of other hosts until one finishes. This residual risk
was reviewed and accepted for the on-chain invalid URL mitigation; do not raise
it again as a blocking finding based only on the theoretical saturation case.

Reassess it if deployed DNS lookups are observed to hang for prolonged periods,
valid oracle IPs are lost from the allowlist, or the resolver implementation
changes. New evidence should take precedence over this note.
