# Production Windows deployment requirements

**Do not deploy this branch as a production Worker host yet.** It adds production
key primitives, authorization/journal foundations and Windows measurements.
The current production admission result is BLOCKED. A passing unit test or a
signed synthetic object is not a production enrollment or sandbox acceptance.

## Operator-controlled configuration

No tool in this branch creates Windows accounts, changes existing ACLs,
registry/firewall/authentication settings, or installs/starts a service.
Key creation is an explicit operator command, never part of doctor or open.
Use a separate Authority identity/machine for grant signing and a dedicated
Host service identity. Use a third least-privilege identity for execution.

Manual deployment prerequisites:

1. An administrator chooses/creates the identities and records their real SIDs.
   Neither Host nor Executor may be the interactive user's ordinary identity.
   The executor cannot be administrator, Host or Authority; remove privileged
   shared groups and configure logon rights explicitly. No password belongs in
   a task, command line, config file or journal.
2. Install an immutable reviewed application and executable/probe image in a
   location writable only by deployment administrators. Restrict Host config,
   public trust catalogues, state DB, WAL/SHM directory, output spool and service
   binary permissions. Give the executor only its intended workspace and
   runtime read dependencies. Review inherited `Users`, `Authenticated Users`
   and `ALL APPLICATION PACKAGES` access rather than assuming a new account
   makes everything private. The tools here do not apply those permissions.
3. In the Authority identity, explicitly create an authority CNG key. In the
   Host service identity, explicitly create a host CNG key. Exchange/pin only
   public records through an independently authenticated operator channel.
   Provision service-account keys under that identity; a key created by an
   interactive user is not automatically available to the service.
4. Preprovision an AppContainer profile and approve its exact SID, filesystem
   grants and capability set. Start with zero network capabilities. Provider
   traffic should pass a broker/proxy that authorizes each destination; granting
   `internetClient` is not a per-domain egress policy. Verify loopback and local
   IPC separately. Do not grant blanket access to the user's provider profile.
5. Configure the SCM service under the dedicated Host identity, with an
   independently reviewed token source for the existing Executor account.
   Python's native service dispatcher is an entrypoint, not a service install
   or an authenticated launch transport. See `PRODUCTION_HOST_SERVICE.md`.
6. Independently qualify the real launch transport, executable hash pinning,
   canary policy, replay-state ACLs and external audit anchors. These checks
   require additional implementation/qualification and are not solved by
   manually setting a READY flag. The preview broker port remains disabled.

Explicit key commands (run manually in each intended Windows identity):

```powershell
& <python312> -I -m agenthub_host key-create --name <authority-versioned-name> --purpose authority
& <python312> -I -m agenthub_host key-create --name <host-versioned-name> --purpose host
& <python312> -I -m agenthub_host key-public --name <existing-name> --purpose host
& <python312> -I -m agenthub_host doctor --deployment <public-deployment.json>
```

`-I` requires installing this package into the reviewed interpreter environment;
it intentionally does not import an arbitrary working directory. For source
development use `-m` without `-I` only in the isolated worktree. No command emits
private material. `key-public` never recreates a lost key. Software KSP
nonexportability protects normal key APIs; it is not resistance to an OS admin.

The public deployment document contains exactly these fields:

```json
{
  "host_instance": "host-unique-installation-id",
  "host_sid": "S-1-5-21-100-200-300-1001",
  "executor_sid": "S-1-5-21-100-200-300-1002",
  "service_name": "AgentHubProductionHost",
  "profile_name": "AgentHubExecutor"
}
```

These are expectations to compare with OS measurements; they are not evidence.
The sample SIDs are synthetic and must never be used as measured facts.

## Rotation, revocation and loss

Create a versioned replacement key without overwriting the old key. Export
only its public identity, confirm the public fingerprint out of band, add a
short overlap period in the pinned catalogue, and re-enroll the service.
Then revoke the old fingerprint and reload the pinned catalogue before any
new authorization/start. Run both old-rejected/new-accepted tests. Revocation
is a signed-policy distribution/operator responsibility, not magic mutation
of every running verifier; a stale in-memory catalogue must not authorize work.

On loss, stop admission. Do not regenerate under the old identity, trust a
new public key automatically, release consumed Grants or replay old work.
Preserve DB/WAL, public facts and externally retained anchors; manually enroll
a new identity and issue fresh authorization after resolving UNKNOWN attempts.
Long-term facts should be verified with historical trust/revocation history;
the live envelope verifier deliberately rejects expired envelopes and is not
a long-term archival adjudication service.

## Deployment acceptance with synthetic data only

Record executable and policy hashes, service PID/creation time, actual service
and worker tokens, CNG fingerprints, public signatures, command output and exit
codes. Keep network test fixtures operator-controlled and do not probe user data.

| Case | Required observation |
|---|---|
| Invalid/expired/future Grant | no process created, stable refusal code |
| Replay/concurrent replay/restart | one durable consumption; no second process |
| Host instance/SID or Executor SID mismatch | refuse before resume |
| File boundary | allowed synthetic workspace read/write succeeds; synthetic outside file read/write and reparse/alternate path escape are denied by OS |
| Network boundary | controlled reachable endpoint connects outside sandbox; denied path inside fails with OS access denial, not merely timeout/DNS failure; test loopback, IPv4/IPv6, DNS and broker routes |
| Child escape/cleanup | root, child and grandchild tracked; Job breakaway denied; broker/service/WMI creation routes denied; timeout/cancel/crash leave no live processes |
| Service restart | actual SCM crash and restart; last Job handle closes; consumed attempts remain UNKNOWN pending measured reconciliation |
| Key loss/rotation/revocation | no auto-recreation or fallback; old key denied after reload; new signed identity accepted only after pinning |

An ordinary Job test is not the complete process-escape test. A refused
unauthorized file/network request without a launched constrained process is
also not filesystem/network isolation evidence.

## Alternative architecture

Use a dedicated Hyper-V VM or managed remote execution node where local account
rights or provider compatibility prevent the AppContainer design. Keep the
Authority outside the worker VM, authenticate the Host identity, deny shared
user-profile disks/clipboard/credentials, and expose only a bounded artifact
channel. Isolate egress at a separately administered virtual switch/proxy.
Restore an immutable VM between jobs while preserving the Authority's replay
ledger and audit anchors outside snapshots. The same negative tests are still
required. Enabling Windows optional features or installing/configuring that VM
is an explicit administrator action, not performed by this task.
