# Separate private identity from public SSO

Tailscale login identifies a person; it does not assert the application's admin
groups. A private TSDProxy request maps to an **existing local account** and reads
its current stored `role` on each request. `Remote-Groups`, email and display-name
headers cannot grant permissions. Unknown or removed accounts are denied.

Configure the upstream trust boundary explicitly when using proxy authentication:

| Setting | Meaning |
| --- | --- |
| `BEHIND_PROXY=1` | Enable the existing reverse-proxy support. |
| `AUTHELIA_URL` | Existing public Authelia portal. |
| `AUTHELIA_PROXY_IPS` | Comma-separated exact socket IP addresses of the public Authelia-enforcing proxy. |
| `TAILSCALE_PROXY_IPS` | Comma-separated exact socket IP addresses of TSDProxy. |
| `TAILSCALE_AUTH_HOST` | Private hostname, without a scheme or port. |
| `TAILSCALE_USER_MAP` | `tailscale-login=existing-local-user` pairs; defaults to the existing `AUTHELIA_USER_MAP` for compatibility with already configured identities. |

Neither proxy IP setting accepts a subnet. The socket address is taken from
Werkzeug's original environment, before `ProxyFix` processes forwarded IPs.
Client-supplied forwarding headers cannot satisfy the peer check. The private
host and matching `X-Tsdproxy-Username` / `Remote-User` values are also required.
Keep proxy addresses stable and review the configuration if networking changes;
an address change should fail closed, not trigger trusting the whole network.

The public proxy must overwrite the identity/group headers after authenticating
the user. Public SSO continues to use its verified Authelia group policy. Private
and public identities cannot select the other provider's role path. Keep Flask
unpublished and restrict backend access to the intended proxy peers; shared
Docker networks are not an independent authentication authority.

Previously issued proxy sessions are invalidated on first use, and both proxy
paths require current identity evidence. Standalone password sessions and display
enrollment are unchanged. Private sessions do not contain cached administrator
roles, so role changes and account removal apply on the next request. CSRF checks
still protect browser writes.

Before rollout, test the candidate image with isolated synthetic accounts and
no production data. Cover user/admin/unknown mappings, forged groups and forwarding
headers, session replay, role changes, account removal, public SSO and CSRF. Retain
the previous image and configuration for rollback. The existing production
release pipeline and TV maintenance window still own rollout scheduling.
