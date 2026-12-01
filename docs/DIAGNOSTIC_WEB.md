# v0.10.0-dev — optional diagnostic service HTTPS

This is not an approved production release. The Windows service keeps
read-only diagnostic collection and optional HTTPS read-only display in
one process. An explicit local field attestation enables Radio policy scores.
Browser reads use published observations. WebSocket notifications tell the
dashboard when a publication changes. See [Radio validation](FIELD_VALIDATION.md).

The service's protected ProgramData/AWQM/config/web.json is optional.
Absent or exactly {"version":1,"enabled":false} disables the listener.
The following is a documentation-only example (TEST-NET; replace locally
with authorized parameters). It assumes service.json contains WLC-1 and
uses a separate collection account.

```json
{
 "version":1, "enabled":true, "authorized":true,
 "bind":"192.0.2.50", "hostname":"awqm.example.invalid", "port":8443,
 "allowed_cidrs":["192.0.2.0/24"], "auth_controller":"WLC-1",
 "cert":"secrets/web-cert.pem", "key":"secrets/web-key.pem",
 "roles":{"example-operator":"operator","example-admin":"admin"}
}
```

Use the approved fixed interface and source CIDR, internal CA certificate
with matching exact SAN, protected TLS key, approved Windows firewall/GPO,
and existing Aruba personal IDs. Do not upload any real values or private
keys to GitHub. No wildcard bind, broad /0 allowlist, or automatic firewall
changes. Default recommendation remains loopback before approval. Use the
configured HTTPS hostname including port; do not bypass trust warnings.

Personal authentication uses only the registered authentication controller,
with pinned known_hosts, no CLI shell, and the same connection gate as
background collection. A busy worker, unknown/high CPU, unavailable session,
or shutdown defers login; no fallback or repeated authentication on another
controller. Existing collection IDs are excluded from the web role map.
Defaults: at most two login attempts per user per 300-second window, 20
global attempts; actual AAA policy remains a site requirement. Secure
host-only cookie, idle/absolute session limits, same-origin POST, logout
CSRF and role checks. Session role mapping changes require a service restart.
Central AAA revocation is not instant.

The service displays stored Radio observations, source validity warning,
current merge coverage and stale/unconfirmed status.
Raw history limited to seven days and 2,000 rows; missing data stays unknown.
CSV/HTML export is field-unvalidated and contains no internal Radio MAC.
An existing authorized user may read old observations when collection fails.
Reports and login/logout/admin status access are recorded in protected
logs/web-audit.db, without credentials or tokens. The protected retention
policy covers 365 days of audit history. Authorized daily/weekly backups can
include the audit database. Access to individual audit records requires local
administrative access. The admin endpoint returns aggregate counts.

## Global search and client detail

Use **통합 검색** in any of the five menus and submit with Enter or **검색**.
Results are grouped into Radios, currently approved client observations, and
incidents from the past 365 days. Each group has independent pagination.
Search by AP name, WLC or band across groups. You can also use a Radio channel
or a displayed Radio, temporary client or incident ID. **현재 목록 필터** filters
only the active Radio or client table.

Select **상세 보기** to inspect a result in its detail panel. Selecting the
temporary client ID in the client table opens the same panel. **전체 페이지에서
열기** opens a separate tab with the observation time, AP, WLC, band, link
metrics and any currently approved Station Stats or correlation fields.
The client ID is a process-local pseudonym. A new tab, refresh, or direct link
checks the active session and revalidates the current publication and metric
approvals. The dashboard clears client values when the observation expires or
is withdrawn. Both operator and admin roles can view eligible ephemeral client
observations. Admin search also provides an explicit retained association
query with the submitted AP name, WLC, band or exact protected client ID.
The optional exact SSID and KST interval apply to the last positive observation
of each segment. The service checks the current grants before counting and
paginating. Filter values travel in the HTTPS form body and are omitted from
the audit event. See [Association history](ASSOCIATION_HISTORY.md).

Admins can filter current Radio results by an exact AP management IP or AP
group. A match requires committed Radio data and a current approved AAC
inventory, anchor, Radio summary and service connection. Group values must
agree across the AP database and Radio summary. The authenticated POST sends
filter values in its body. Responses contain the existing public Radio fields
and the audit records only the access event. The lookup reads cached data.
An absent result can mean missing approval, expired input or an unresolved
mapping. The ordinary operator Radio search does not search these fields.

## Account interests

Open a Radio detail and select **동일 물리 AP Radio 조회** to confirm the
physical group. Add the AP or Radio to the tab, then choose **서버 저장** in
**관심 대상**. The account shares 20 saved slots between APs and Radios.
After signing in or refreshing, choose **서버 저장 목록 불러오기**. A saved AP
can reopen through a different Radio on the same physical AP after a restart
or rename. When its mapping is absent, the account can still delete the AP.
The SQLite AP table stores the keyed digest of the scoped physical identity,
creation time and account owner. Public IDs rotate with the running service.
Verified backups of interests.db preserve the protected digest key. An account
entry lasts until the operator deletes it. Clients stay in tab memory because
the live ID rotates and the separate 30-day history requires admin grants.

## Administrative status

**장애 및 이력** opens the current incident list. Set **조회 기준 시각 KST**
and choose **과거 시점 조회** to read the last recorded evidence revision and
operator review up to a time in the last 365 days. Its state describes the
recorded RF condition at that cutoff. Choose **현재 이력 조회** to return to
the live detail and report actions.

In **운영 관리**, admins can inspect aggregate role counts, certificate lifetime
with 30-day renewal and 7-day urgent notices,
audit totals, SQLite file sizes and free capacity at the last maintenance pass.
SQLite size includes WAL and shared-memory files in the data directory. Expiry
remains driven by the existing protected retention settings. Account mapping,
approval policies and restore operations use the protected local procedures.

Actual network sharing, certificate chain/client trust, Windows firewall,
service ACL, WLC account/CPU and 72-hour field operation are not verified
by hosted CI. Source HTTPS integration tests use generated certificates
and invented data, not real WLCs. The original synthetic demo and local
authentication preview remain separate.

### Downloading reports

Radio history, incident and administrator-only CL02 export links submit a
background rendering job. The session that requested the export can read
its status and download the result once. A listener admits up to 24 jobs,
with two workers and two pending or retained jobs per session. Each result
is limited to 4 MiB, all retained results together to 16 MiB, and each
completed result expires after 120 seconds. Closing the service clears
in-memory jobs. The bounded direct CSV and HTML endpoints still support
existing clients. Both paths apply the export's original permissions,
escaping, audit and query limits.
