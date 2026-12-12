# Batocera coordination (v0.11.3c.4 investigation)

## Status and scope

Experimental checkpoint 5h.4e, completed 2026-12-10. Native EmulationStation launch of a synthetic emulator and subsequent restoration passed. This is not a production installation procedure, real RetroArch validation or authorization to synchronize saves. See [STEAMDECK_COORDINATION.md](STEAMDECK_COORDINATION.md), [EMULATOR_COORDINATION.md](EMULATOR_COORDINATION.md) and [EXECUTION_LOCK.md](EXECUTION_LOCK.md).

Observed environment: Batocera v44 (2026/11/16 build), Python 3.14.5, uvloop 0.22.1, EmulationStation native graphical supervisor, CIFS-backed ROMs, saves and BIOS. Compatibility is limited to the tested runtime and fingerprints.

## Experimental architecture

A temporary private root-owned directory on local /run tmpfs contains an existing regular single-linked execution.lock (0600, empty), a launcher and synthetic emulator. The launcher checks runtime fingerprints, opens and validates the lock without following symlinks, acquires exclusive nonblocking flock before entering the native lifecycle, and retains its descriptor until lifecycle completion. Contention returns 75; explicit validation failures return 125. No explicit LOCK_UN is used.

The native lifecycle is Emulator.create / async context entry / Emulator.run / context exit, through the native _run orchestrator. A scoped Command.run adapter clones the original function with a private globals mapping and an asyncio facade; only the expected subprocess creation receives pass_fds and close_fds=True. Global asyncio is not patched. A scoped before_run hook registers the expected dynamic command. The synthetic fixture factory substitutes the emulator, not the native orchestrator. Original methods are restored on exit; normal restoration and child termination were observed. Exception-path coverage remains incomplete.

The synthetic child verifies the inherited descriptor, metadata and kernel flock record, waits approximately 180 seconds and closes its descriptor. The shared open file description retains the lock until the last relevant reference closes. Parent-death and child-death tests were conducted separately from the native graphical launch. Never unlink or replace a live coordination lock. Native launches bypassing this adapter remain uncoordinated.

## Native graphical experiment

A second isolated graphical EmulationStation instance was not adopted: the available SDL/display stack did not provide a qualified independent headless backend. Instead the native supervisor was suspended and resumed in a controlled maintenance window. The three CIFS mounts were temporarily made read-only at the local VFS mount level, preserving their identities. This does not fence other NAS clients.

A temporary read-only bind mount of es_systems.cfg added one synthetic system and one synthetic ROM entry while preserving all 256 original XML system definitions. The entry invoked the isolated Python launcher with --fixture. The live catalog gained one system. The game was launched using the controller; launcher and child held the same lock inode, concurrent probes and independent flock returned 75, and normal child exit released the lock. The launcher reported successful native lifecycle and method restoration. No real RetroArch game was launched during this campaign.

Native preupdate hooks can write ROM/save directories (including Steam and Flatpak metadata); do not assume catalog reload is read-only. Whether a particular reload path invokes those hooks was not established.

## Validation and restoration

| Check | Result |
|---|---|
| Separate synthetic parent SIGKILL | Child retained lock; contention deferred; eventual release observed |
| Separate synthetic child SIGKILL | Native lifecycle returned normalized 137; parent closed lock |
| Native graphical launch | Synthetic child inherited lock; concurrent acquisition refused; normal exit |
| Native XML restoration | Original content and inode restored; temporary bind removed |
| Storage restoration | All three original CIFS mount records restored RW |
| Native catalog | Original response bytes restored; 38 systems |
| Native components | 16/16 selected SHA256 fingerprints unchanged |
| ES configuration inventory | 290 regular files compared; 285 identical; four rotated logs and one expected LastSystem change |
| Evidence | Two archives copied to workstation; expected SHA256 and archive readability verified |
| Cleanup | Six explicit temporary targets removed; no experimental kernel lock remained |
| Independent post-cleanup | J.7f.1 and J.7f.2 passed; J.7f.3 visual checks 6/6 |

The final native catalog SHA256 was 9b96ddffbc7d1d73e22c8b0c3a7991f554ee91a33b49cf12cdb65194a18d5183. The final native XML SHA256 was 9b6da442544c92381eb3f6a18c58bad4cd4d56e53374637a9af7ed33a09d68c5. The final native ES remained under its native supervisor with the original mount namespace. No persistent RetroSync installation was left behind.

Evidence archives are retained privately, not committed: raw configuration, logs and mount records may expose personal or infrastructure information. The checks cover selected components and regular-file contents, not all metadata, all NAS data or every possible kernel reference. Process and mount inspections are snapshots, not atomic exclusion guarantees. No real emulator write test was performed.

### Observed incidents

- Display remained black after native resume despite a responsive API and existing ES window. Switching TV input restored display without an observed ES restart. Root cause unconfirmed.
- Physical display hotplug caused an earlier native ES restart; ancestry was requalified rather than assuming a fixed PID.
- Initial configuration comparison used incorrect rotated log filenames; corrected allowlist passed.
- Initial cleanup mount inspection encountered EINVAL for a zombie process. Revised inspection classified the zombie explicitly and rejected unexpected active-process errors.
- Cleanup was a one-time dismantling of a retired fixture, not a production lock-removal protocol. It was non-atomic and performed only after reference checks and exclusive acquisition.

## Persistence and trust constraints

Do not install privileged Python code or coordination locks in the SMB-writable /userdata tree. The observed Samba configuration permits guest writes as root; restrictive Unix modes alone do not establish trust there. Isolated Python invocation (-I -B) reduces import-path exposure but does not secure the whole system.

A self-contained /boot/boot-custom.sh bootstrap reconstructing trusted runtime files under /opt and /run is a candidate, not an implemented design. The observed upgrade cleanup explicitly preserves boot-custom.sh, not arbitrary neighboring payload directories. Boot scripts do not provide a proven fail-closed barrier to native ES startup. A free lock alone is insufficient if launcher coverage is not verified. Do not recreate the lock while participants may survive.

## Remote coordination

An SSH process snapshot is not a lease. An SSH disconnect must not release a Batocera-side lock while the Deck can still write directly to the NAS. Prefer investigating a remote agent performing the actual NAS write while holding the local lock, or a separately proven fencing protocol. No TTL-based safety assumption, distributed lease or remote write authorization is established.

## Next checkpoint

1. Recover the exact private launcher and child sources from the retained evidence; verify their recorded SHA256 before adaptation.
2. Review and parameterize fixture identity and runtime paths; remove machine-specific details. Keep fixtures separate from production code. Requalify modified fixtures rather than claiming the original test covers them.
3. Complete pending exception restoration tests (5h.3c.3) and final isolated validation (5h.3c.4).
4. Freeze and validate command argv and relevant environment at actual spawn, not only at hook registration; the current adapter has a mutable-command gap.
5. Qualify actual Libretro/RetroArch lifecycle, exit handling, logging/profiler finalization and lock lifetime before any real save-write authorization.
6. Design persistent enrollment, coverage verification and remote coordination; then integrate endpoint stability and safe execution validation.

The wider v0.11 safe execution work remains incomplete. No production save transfer, automatic enrollment, history update or distributed coordination is authorized by this checkpoint.
