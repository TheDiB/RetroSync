# Steam Deck coordination (v0.11.3c.3f)

## Status and scope

Experimental, cooperative, local-only coordination. Validated implementation checkpoint: `244830c0ac8f6fea87ab29684af3d3355030022d`. This document records the prototype and its evidence, not an installation recommendation or production authorization. No automatic enrollment, save transfer, history update or distributed lease is implemented. See [EMULATOR_COORDINATION.md](EMULATOR_COORDINATION.md) and [EXECUTION_LOCK.md](EXECUTION_LOCK.md).

## Architecture and rationale

The host Python adapter validates the observed Steam command and replaces only its final RetroArch launcher with the internal shell adapter. The Steam launch wrapper, reaper and Sniper runtime entry point remain in the chain. The shell acquires the exclusive nonblocking Linux flock **inside** the runtime, then execs RetroArch with FD 3 open. RetroArch and Mist inherited that descriptor in the tested environment. The host synchronization prototype independently acquires the same inode through local_execution_lock and fixture_admission.

A host-side flock wrapper was insufficient in experiments: descriptor inheritance across the runtime was not reliable, and a separate holding parent could die while its emulator survived. Acquisition inside the runtime avoids that particular lifetime mismatch. The experimental run-in-sniper helper was used for investigation, not adopted as a launcher dependency.

The lock is advisory, attached to an open file description, and remains held until the last relevant reference closes (unless explicitly unlocked). The acquisition PID shown by Linux may already have exited. Never unlink or replace the lock to clear contention. A native launch bypasses this protocol.

## Fixture contract

Use an existing trusted, private, canonical absolute directory on a local Linux filesystem, outside production saves and NAS shares. The launcher pair requires directory mode 0700, current ownership, and an existing regular non-symlink lock named retrosync.lock, mode 0600, owner current user, link count one. The Python adapter checks the runtime script is regular, privately owned, single-linked and owner-executable. The fixture profile requires two regular private single-linked configuration files, retroarch.base.cfg and retroarch.test.cfg, mode 0600. The runtime checks their readability as well.

The directory and its ancestors must be trusted and not concurrently mutated. Filesystem locality is a caller assumption, not automatically established by these adapters. The generic Python execution lock can create a missing lock and accepts private modes more broadly; use the stricter launcher contract for shared fixtures. The runtime does not create, truncate, replace or unlink the lock.

## Host adapter

`steamdeck_launcher.py` accepts FIXTURE_DIR, optionally --fixture-config, then -- and the exact supported Steam argv. Example syntax for an already prepared experimental fixture (not a production setup procedure):

```text
/usr/bin/python3 /absolute/private/fixture/steamdeck_launcher.py /absolute/private/fixture --fixture-config -- %command%
```

The supported argv consists of the Steam steamrt64/steam-launch-wrapper, --oom-score-adjust 900 --, steamrt64/reaper, SteamLaunch AppId=1118310 --, SteamLinuxRuntime_sniper/_v2-entry-point, --verb=waitforexitandrun --, and RetroArch/retroarch.sh. Paths are derived from the RetroArch working directory ending in steamapps/common/RetroArch. Unknown structures and extra arguments are rejected. The adapter passes the observed lock device and inode to the runtime script and uses os.execv. It does not acquire the lock itself.

Python Path/PurePosixPath normalize some lexical path components; the Python and shell checks are not identical for every possible spelling. The runtime independently validates the canonical root. The adapter does not authenticate Steam binaries or validate the contents of the official launcher.

## Runtime adapter

`steamdeck_runtime.sh` accepts --lock-device DEVICE --lock-inode INODE and optionally --fixture-config, in that order. It checks root, working directory suffix, emulator availability, flock availability, lock metadata and identity. It opens FD 3 read-only through a function redirection, verifies descriptor metadata and identity, acquires /usr/bin/flock -n -E 75 3, and rechecks the path identity. It extends LD_LIBRARY_PATH with the current working directory for Mist and execs ./retroarch. The fixture profile supplies only the two fixed configuration paths via --config and --appendconfig. The standard profile supplies no configuration arguments and is not an isolated test profile.

The function redirection replaced a special-builtin exec redirection that could terminate the shell with status 1 before the intended error handler. The host root mode was also tightened to exactly 0700.

| Outcome | Intended status |
|---|---|
| Lock contention | 75 |
| Explicit validation or acquisition error | 125 |
| Successful exec | Emulator exit status |

The tested missing-lock-at-open case returns 125. These are not exhaustive guarantees for every shell failure (for example a failing special-builtin exec). Emulator exit codes can overlap the adapter codes. The real Steam UI refusal was observed, but its internal status 75 was not directly captured.

## Synchronization-side admission

local_execution_lock uses a nonblocking exclusive flock on the same local inode, checks ownership and metadata, and closes its descriptor on context exit. fixture_admission checks the emulator detector only after acquiring the lock. STOPPED yields ADMITTED / LOCAL_FIXTURE_ADMITTED; contention yields DEFERRED / LOCK_BUSY without calling the detector. Running, unknown or failed detection defers. Invalid roles are blocked.

Callers must check admission and keep the context open throughout protected activity, including relevant children. Reports are diagnostic, not authorization tokens. write_authorized and coordination_verified remain false. A process snapshot alone is not a lease; neither adapter prevents uncoordinated writers.

## Validation evidence

Real environment: one Steam Deck, SteamOS 3.9.5 stable build 20261023.100, host Python 3.14.6, Steam RetroArch 1.22.2, Sniper runtime. Local ext4 fixture. Host and runtime mount namespaces differed while lock device/inode matched. No claim of compatibility with other Steam versions, launch profiles, distributions or filesystems.

| Campaign | Evidence |
|---|---|
| O | Initial real runtime inheritance and restoration study |
| P | Shell fixture validation, contention and parent-death lifetime experiments |
| Q | Host argv transformation, cross-namespace identity, invalid arguments and contention |
| R | Real Steam fixture profile, bidirectional contention, normal and forced exits, SRAM autosave during gameplay, native restoration |
| S | Targeted real Steam revalidation after the shell redirection and Python root-mode fixes |

R observed the same lock in RetroArch and Mist, including after Mist termination while RetroArch survived. Forced RetroArch and Python termination released the lock in the tested cases. Wario Land II fixture gameplay produced repeated SRAM hash changes while sampled synchronization attempts deferred; closing content retained the lock until emulator exit. This was sampled observation, not continuous monitoring or proof for all cores.

S used the updated adapters at the checkpoint above, without loading a game. Both real launches inherited FD 3 in RetroArch and Mist; Python deferred while RetroArch held the lock; a real Steam launch was refused while Python held it; normal exit and Ctrl+C released it; relaunch and final admission succeeded. The lock identity remained unchanged at every checkpoint. Native launch was restored, Steam Cloud re-enabled, no conflict reported, playlists and configuration confirmed by the operator.

### Automated regression

At the validated checkpoint: 288 tests passed on SteamOS (2.981 s); Windows Python 3.14.10 ran 288 tests, 227 passed and 61 skipped (1.376 s). Linux-only tests are not validated by Windows skips.

- tests/test_steamdeck_launcher.py: 28 tests covering command construction, strict arguments, metadata and fixture profile.
- tests/test_steamdeck_runtime.py: 22 Linux tests covering profiles, exit codes, contention, malformed inputs, lock disappearance before open, normal/forced release and descendant retention after parent death.
- The descendant regression uses a forked fake emulator, not the actual Mist executable; it complements rather than replaces real runtime evidence.

```sh
python3 -B -m unittest discover -s tests -p 'test_steamdeck_launcher.py' -v
python3 -B -m unittest discover -s tests -p 'test_steamdeck_runtime.py' -v
python3 -B -m unittest discover -s tests
```

### Production integrity observations

Manifests were collected before and after the isolated experimental portions, before native restoration. They cover regular files in local saves, Steam playlists, Steam config and official retroarch.cfg. Strict identity means matching path, size, SHA-256 and mtime, not all filesystem metadata.

| Campaign | Content identical | Strict identity |
|---|---:|---:|
| R | 263/263 | 261/263 |
| S | 272/272 | 270/272 |

S included 104 local save files, 112 playlists, 55 config files and one main configuration. All 104 local saves were strictly identical. No regular files were added or removed; 25 excluded symlink entries had unchanged path membership. Symlink targets were not compared.

Both campaigns observed mtime-only changes to config/steam_autocloud.vdf and config/remaps/steam_autocloud.vdf, with equal deltas within each campaign (R: 411.447959951 s; S: 46012.024580361 s). These are differences between recorded mtimes, not campaign durations. Steam client activity is a plausible explanation, not established attribution. Do not artificially restore these timestamps. Official launcher and configuration hashes remained unchanged at the reported checkpoints. R also had earlier exploratory side effects (history entry and inherited RetroAchievements connection) before the corrected fixture profile.

## Experimental operation and restoration

Before any repeat experiment, verify the current Steam launch chain, clean checkpoint, private fixture metadata, local filesystem, lock identity, absence of RetroArch/Mist and lock holders, and hashes of official and deployed files. Keep private backups and a fresh production manifest. Fixture configurations must explicitly redirect saves, states, logs, playlists, history, remaps, core options and other relevant writable paths; disable native Cloud Sync, RetroAchievements, history and config saving, and review inherited settings. Official cores and other read resources may still be shared. This is not a sandbox.

Record initial Steam launch options and Steam Cloud state. Disable Steam Cloud temporarily for the experiment and use only the isolated fixture profile. Inspect /proc/locks and /proc/PID/fdinfo/3 for both RetroArch and Mist, comparing device/inode against the host file. Do not assume a PID from a previous run remains valid. Verify contention in both directions and release after exit. Stop on unexpected results; do not delete the lock or proceed to real save operations.

After closing the experimental emulator and releasing any Python holder, compare fresh manifests and component hashes before restoring Steam settings. Restore the original launch options and Steam Cloud state, allow synchronization to settle, and check for conflicts. Verify native launch without fixture arguments or fixture lock, and check the normal playlists and configuration. Do not overwrite official configuration to force restoration. Keep fixture data private: copied configurations may contain credentials, and manifests and logs may expose local paths. Never commit them to the public repository.

## Remaining limits and next steps

The protocol is cooperative, not mandatory locking or a security boundary. It assumes trusted local paths and stable participating writers. Direct launches, other applications, native Cloud Sync, Steam Cloud and other NAS clients can bypass it. The exact Steam argv is intentionally brittle and must be revalidated after relevant updates. Descriptor lifetime and delayed writes are not proven for every emulator/core/descendant. Integrity manifests are snapshots, not exhaustive filesystem auditing or continuous observation. No production authorization is granted.

Next: v0.11.3c.4 Batocera coordination study, then global coordination validation, file/endpoint stability and integrated validation. A remote process snapshot or SSH connection alone is not a remote lease. Network loss and uncertain remote activity must fail closed. Production integration remains subject to the execution contract and subsequent safe-write and recovery work.
