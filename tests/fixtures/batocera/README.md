# Batocera native launcher qualification fixtures

**Status:** experimental — G.3.4b portable fixture; G.3.5 nominal qualification passed on 2026-12-12. Not production-ready.

These fixtures investigate whether RetroSync can coordinate local emulator execution and save synchronization using a shared Linux `flock` that survives the death of the launcher while its child remains alive. They are not a production launcher, a synchronization service, or an installation mechanism for Batocera.

See [Batocera coordination](../../../docs/BATOCERA_COORDINATION.md) and [Steam Deck coordination](../../../docs/STEAMDECK_COORDINATION.md) for the wider design and historical experiments.

## Files

| File | Purpose |
| --- | --- |
| `batocera_launcher_integrated.py` | Compatibility checks, lock admission and scoped native launcher adaptation. |
| `fixture_emulator.py` | Synthetic child that verifies the inherited lock, waits 180 seconds, verifies it again and closes its descriptor. |

The distribution manifest `SHA256SUMS`, when supplied, verifies the two scripts against the candidate release. It is not a signature. The launcher also pins the child's SHA-256 internally; changing the child requires a deliberate update of that fingerprint and requalification.

## Supported environment

The candidate intentionally accepts only the following native environment:

- Batocera version string `44 2026/11/16 12:25`.
- Python 3.14.5, invoked as `/usr/bin/python3 -I -B`.
- uvloop 0.22.1, Linux `/proc` and `flock`, and `findmnt` available under `/usr/bin:/bin`.
- Real and effective UID 0; a trusted local administrative environment.
- All nine native SHA-256 fingerprints embedded in `FINGERPRINTS` must match. These cover `/usr/bin/batocera-launch`, the `batocera_launch` command, CLI main, launch, CLI arguments, profiler, logging and emulator modules, and `batocera_launch_libretro/emulator.py` under `/usr/lib/python3.14/site-packages`.

A different build is unsupported until reviewed and qualified. Do not bypass checks or regenerate fingerprints merely to make a test pass.

## Prepare a fresh campaign

The following is a reference procedure for a new controlled qualification campaign, not an instruction to install a production launcher. Use a dedicated test host or an approved maintenance window. Do not run during a real emulator session. These scripts do not detect or coordinate an unmodified native RetroArch launch.

Verify the downloaded files against the trusted candidate manifest before transferring them. For a repository checkout without a distribution manifest, create a staging-only `SHA256SUMS` from the two literal expected hashes below (not from the files being checked). On a trusted Linux staging host, from the extracted distribution directory:

```sh
sha256sum -c SHA256SUMS
```

Expected candidate hashes:

```text
f8e1bca30b99996448ffecaba91abcb71d4e4584aeb7f491da9fdfb435c27cd3  batocera_launcher_integrated.py
543d47761a0c51cd0d8b2727823e6f9bbffe5be0ff114cac4f73d524129ff6cf  fixture_emulator.py
```

In a root shell on the test host, set `SRC` to the actual trusted staging directory containing the verified scripts and manifest. Run this preparation once only, never to repair an existing campaign:

```sh
set -eu
: "${SRC:?Set SRC to the verified staging directory}"
(cd "$SRC" && sha256sum -c SHA256SUMS)
umask 077
ROOT=$(mktemp -d /run/retrosync-test.XXXXXXXX)
chown 0:0 "$ROOT"
chmod 0700 "$ROOT"
install -o 0 -g 0 -m 0600 "$SRC/batocera_launcher_integrated.py" "$ROOT/"
install -o 0 -g 0 -m 0600 "$SRC/fixture_emulator.py" "$ROOT/"
( set -C; : > "$ROOT/execution.lock" )
chown 0:0 "$ROOT/execution.lock"
chmod 0600 "$ROOT/execution.lock"
(cd "$ROOT" && sha256sum -c "$SRC/SHA256SUMS")
printf 'Campaign root: %s\n' "$ROOT"
```

Use an absolute `SRC` path. If preparation fails, stop and inspect the partially prepared directory; do not blindly rerun against it. Record the printed root and reuse it in every observer shell. The root must be a canonical direct child of `/run`, named `retrosync-test.` followed by one or more ASCII letters, digits, underscores or hyphens, on tmpfs. The directory must be root:root 0700; both scripts and the empty regular lock must be root:root 0600 with one hard link. The lock must share the directory's device and must not be a separate mountpoint. Invoke the launcher from its installed location. Never stage privileged executable code on an SMB-writable share.

## CLI and expected results

For each command, record the actual shell exit status immediately (`rc=$?; printf 'exit=%s\n' "$rc"`). Use an interactive shell without `set -e` for expected nonzero results.

```sh
/usr/bin/python3 -I -B "$ROOT/batocera_launcher_integrated.py" --root "$ROOT" --check
/usr/bin/python3 -I -B "$ROOT/batocera_launcher_integrated.py" --root "$ROOT" --probe
/usr/bin/python3 -I -B "$ROOT/batocera_launcher_integrated.py" --root "$ROOT" --fixture
```

Run the modes separately and stop on unexpected results. `--root` is required; exactly one mode is required. `--help` is handled by argparse and exits successfully without qualification. Invalid arguments normally return 125.

| Mode | Expected behavior |
| --- | --- |
| `--check` | Runtime and compatibility checks; `COMPATIBILITY CHECK: PASS`; no lock acquisition. |
| `--probe` | Compatibility checks, nonblocking exclusive lock acquisition and verification, then descriptor closure; `LOCK PROBE: PASS`. |
| `--fixture` | Compatibility checks, admission, synthetic native orchestration and child execution; approximately 180 seconds plus overhead; restoration and `INTEGRATED FIXTURE: PASS` on success. |

A successful check is not admission. A successful probe is not a reservation after it exits. Neither proves that an uncoordinated emulator is stopped.

The internal child interface is `child --root PATH --fd N --lock-device D --lock-inode I`. It is constructed by the parent and is not a standalone launch command. The child requires an already inherited, inheritable descriptor (at least 3) with the expected exclusive FLOCK in `/proc/self/fdinfo`. It never acquires a second lock.

## Coordination design

The parent captures directory and lock device/inode identities once per invocation in immutable configuration. It opens the directory and then the existing lock relative to that directory descriptor, using `O_NOFOLLOW` and `O_CLOEXEC`. It acquires `LOCK_EX | LOCK_NB`, checks path and descriptor identities and verifies the kernel lock. Contention returns `DEFERRED: LOCK_BUSY`.

The native `_run` orchestrator is exercised with a substituted fixture factory. The fixture explicitly invokes the inherited Libretro `before_run` hook and native `Command.run`; it does not exercise the complete native Libretro emulator lifecycle. The adapter registers exactly one authorized command, freezes arguments and environment, checks effective spawn arguments and streams, and injects `pass_fds=(lock.fd,)` and `close_fds=True` through a scoped asyncio facade. The global asyncio factory is not replaced. Native class methods are temporarily adapted in memory and restored using `finally` blocks.

The parent descriptor is non-inheritable by default. Explicit descriptor passing lets the child share the same open file description and lock. Neither participant calls `LOCK_UN`; each closes its own descriptor. The lock is released when the final reference is closed. No script creates, truncates, replaces or unlinks the lock.

## Qualification checklist

The following are acceptance targets for a new campaign. Items 1–5 passed in the G.3.5 native nominal campaign; items 6–7 are not fully qualified for this version.

1. Check both script hashes and all runtime/native compatibility checks.
2. Verify an idle probe returns 0 and closes its descriptor.
3. Start the fixture in one shell. In another shell using the exact same root, inspect the reported parent and child PIDs and their `/proc/<pid>/fdinfo/<fd>` entries. Confirm the same device/inode and exclusive FLOCK. Native stdout/stderr are piped, so child output may not be immediately visible; use the reported spawn PID and independent observation.
4. While the child is alive, run a concurrent probe and fixture invocation separately; both should return 75 with `DEFERRED: LOCK_BUSY`. An independent `flock -n -E 75 "$ROOT/execution.lock" true` should also return 75. If any contender is admitted, stop the campaign.
5. After normal completion, verify the lifecycle markers, method restoration, parent closure, absence of the identified processes and kernel lock, and a fresh probe returning 0. Recheck script hashes and lock identity.
6. Qualify invalid arguments, wrong permissions, missing or replaced lock, mismatched child hash and command mutation using separate controlled test environments. Never replace the active campaign lock to test a failure.
7. In a separate approved fault-injection campaign, repeat parent-death and child-death tests using verified process identities; verify that surviving references retain the lock and that the final reference releases it. Exception and cancellation restoration tests remain outstanding.

Do not infer a pass from a single log marker. Record exit status, process identities, lock evidence and restoration results. Do not publish raw evidence containing private paths, credentials or configuration.

## Exit status contract

| Code | Meaning in the fixture |
| --- | --- |
| 0 | Successful requested operation (or help). |
| 75 | Admission deferred due to lock contention (`EX_TEMPFAIL` convention). |
| 125 | Blocked by invalid arguments, compatibility/invariant failure or launcher exception (project convention inspired by wrapper tools). |
| 130 | Keyboard interruption, or propagated/normalized child result. |
| 137 | Normalized child SIGKILL result (`128 + 9`), or an identical explicit exit value. |
| 143 | Normalized child SIGTERM result (`128 + 15`), or an identical explicit exit value. |

Native integer results 0–255 are propagated; negative results -64 through -1 are normalized to 128 plus the absolute value. Other values are rejected. Numeric codes can collide with explicit child exit values; use diagnostic messages and independent process evidence to establish origin. A structured machine-readable result is future work. See the [BSD exit status conventions](https://man.freebsd.org/cgi/man.cgi?query=sysexits&sektion=3) and [Bash exit status](https://www.gnu.org/software/bash/manual/html_node/Exit-Status.html).

## Trust boundaries and known limitations

- This is privileged experimental code, not a sandbox. No intended writes to ROMs, BIOS, saves, native configuration, `/boot` or native Python files; this is a design scope, not kernel-enforced isolation.
- All cooperating invocations must use one stable directory and lock inode for the entire campaign. Dynamic identity capture does not prevent split-brain if a privileged actor replaces the lock between invocations. Checks are not atomic against hostile privileged changes or mount changes.
- Fingerprints and metadata checks do not authenticate every imported dependency or prevent concurrent privileged file replacement. Use trusted code, filesystem and environment. The effective environment is checked against a frozen snapshot, not fully sanitized; PATH resolution of `nice` and mutable subprocess environment handling remain review items.
- Restoration is attempted in `finally`, but final independent restoration assertions are reached only on normal completion of the orchestration block. Exception/cancellation paths and cleanup-error precedence still require qualification.
- No real RetroArch/Libretro lifecycle, remote lease/fencing, NAS write coordination, persistent bootstrap, upgrade survival or production admission guarantee is established. SSH connectivity is not a lease.
- Do not install into user site-packages, modify native launcher files or register an EmulationStation system using this procedure. The earlier graphical campaign used separate controlled storage protections and restoration steps.

## Teardown

Keep the root and lock unchanged until all participants and observers are finished. Before removing anything, independently confirm that the identified parent and child have exited, no process retains the lock or references the campaign, no campaign mount remains, and no new invocation can start. Record evidence and verify hashes. Use a separately reviewed, guarded cleanup procedure for the exact campaign root; do not use wildcard deletion or unlink a live lock. `/run` is volatile across reboot, which is not a substitute for controlled cleanup or persistent production coordination.

## Qualification history

The original machine-specific prototype passed the 5h.4e campaign, including synthetic child launch through native EmulationStation, lock contention and controlled restoration of the native environment. Earlier isolated experiments exercised parent and child SIGKILL behavior. Those results apply to the historical scripts, not automatically to this portability candidate.

G.3.4b replaces fixed campaign paths and lock identities with explicit configuration and per-invocation identity capture.

### G.3.5 — portable fixture qualification (2026-12-12)

The two scripts identified by the hashes above passed the scoped qualification campaign. No script changes were made between qualification and preparation for versioning.

| Stage | Observed result |
| --- | --- |
| Static review and local Linux checks | Syntax and fingerprint checks; lock admission, contention, inherited descriptor checks, final release, replacement detection and selected invalid CLI/exit-code cases passed. Local tests used Python 3.13.5 and bypassed native compatibility checks; they were not a Batocera qualification. |
| Temporary native deployment | Fresh root and lock on tmpfs; both script hashes and metadata verified. |
| Compatibility and probe | Native runtime and all nine fingerprints passed; idle probe returned 0; external lock holder caused probe to return 75; subsequent probe returned 0. |
| Integrated fixture | Parent and synthetic child shared the same lock device/inode and mount ID; independent fdinfo showed exclusive FLOCK in both processes. Native orchestration, nominal method restoration and parent closure passed; exit 0. |
| Concurrent admission | Probe, second fixture and independent flock each returned 75 while the original fixture held the lock; original kernel lock remained present. |
| Post-run recovery | Both processes absent; no residual kernel lock; fresh probe and independent flock returned 0; script hashes and object identities unchanged. |
| Guarded teardown | Exclusive maintenance lock acquired; 56 processes inspected with no campaign references detected; exact campaign objects removed; exit 0. |
| Final native checks | Nine native fingerprints and original XML hash/identity matched; three CIFS sources and read/write mount modes matched; EmulationStation API returned HTTP 200; visual checks passed 6/6; tested experimental paths and kernel lock absent. |

The native campaign ran on the supported Batocera build with a new campaign root and lock inode, without suspending EmulationStation, changing CIFS mounts, substituting native XML or rebooting during the tests. The synthetic fixture was invoked from SSH, not through a new graphical EmulationStation registration. No real RetroArch game was launched. Native integrity checks were targeted, not a full filesystem or NAS content audit. Process inspection was a snapshot under the trusted-administrator/no-new-invocations assumption.

The local Linux checks included closing the parent lock descriptor while the child remained alive, then killing the child; this is not a parent-process-death test. Native parent/child death, exception and cancellation restoration, the remaining negative test matrix, real emulator lifecycle, persistence and remote coordination remain outstanding for this portable version. Historical fault-injection results do not replace these tests.

Next: G.3.6 versioning, exception qualification (5h.3c.3) and final isolated validation (5h.3c.4). Raw evidence and private configuration are not part of the repository fixture.
