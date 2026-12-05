# Install, upgrade, roll back and remove

Use a private working directory you control. No elevation, activation, scheduled task, service installation or global package installation is necessary. Use the same supported Python major/minor for all wrappers; `PYTHON_BIN` selects its full executable path (not a shell command). The authoritative version is printed by `install.ps1 --version` or `bash install.sh --version`.

## Install and start

Choose a **new, absent** local data path outside the release. Do not create the leaf yourself. The installer will create it privately, or recognize an already validated data directory from v0.1.3 or v0.1.4. It refuses to claim an existing unmarked directory, even an empty one, or repair its permissions. On Windows use a fixed local volume with private ACL support and a suitably private parent (CPython 3.13+ supports private directory creation with mode `0700`). On POSIX, links and unsafe ownership/modes are refused.

## v0.1.4 or 0.2.0rc2 to 0.2.0

1. Stop v0.1.4 and make a SQLite-consistent backup of its private data directory.
2. Extract 0.2.0 into a new application directory and verify `MANIFEST.sha256`.
3. Point the new release at the existing data directory and start it in the foreground.
4. Verify `/api/version` reports `0.2.0`, then test messages, an echo job, voice discovery, and speech with `play:false` before enabling speakers.
5. To roll back, stop RC2 completely and launch the preserved v0.1.4 directory against the same data. The additive playback table is ignored by v0.1.4; no schema downgrade is required.

An isolated qualification preserved a v0.1.4 message through RC2 open and a subsequent v0.1.4 rollback. Never run both releases against the data directory simultaneously during an upgrade or rollback.

Windows PowerShell, from the verified release:

```powershell
$env:SAMWISE_DATA_DIR = Join-Path $HOME 'SamwiseData-013'
.\install.ps1 --wheelhouse 'D:\my-trusted-wheels'
.\run.ps1
```

POSIX/Bash:

```bash
export SAMWISE_DATA_DIR="$HOME/SamwiseData-013"
bash install.sh --wheelhouse "$HOME/my-trusted-wheels"
bash run.sh
```

The wheelhouse must contain the trusted wheels for the lock, **target OS, architecture and interpreter**, including transitive dependencies. Prepare it in a separate environment using `python -m pip download --only-binary=:all: -r requirements.txt -d <wheel-directory>`. The installer's `--wheelhouse` (or `SAMWISE_WHEELHOUSE`) uses no package index, cache or fallback and never prompts. Omitting both allows pip to use the normal package index. Startup does not invoke pip.

If PowerShell scripts are disallowed by local policy, do **not** change machine or user policy. Use an approved invocation environment or run `python -I -B packaging/deploy.py install --wheelhouse <directory>` followed, **from the release directory**, by `.\venv\Scripts\python.exe -E -s -B -m samwise_companion`. The direct module form uses the app's own data validation but bypasses the wrapper's venv receipt check.

Start runs in the current terminal; verify `http://127.0.0.1:8787/api/health` (or the chosen `SAMWISE_PORT`) reports the expected version. To stop, press **Ctrl+C in that terminal** and wait for application shutdown and the process to exit. There is no background process manager or kill-by-name command. Stop before upgrade, rollback, backup or removal.

## Upgrade with the old release intact

1. Stop the old instance normally. Keep its release, runtime, configuration and data intact. Take a private backup, including a consistent **standalone SQLite database** from the stopped app (no pending `-wal`, `-shm` or `-journal` siblings). Do not copy just the main file from a running WAL database. The database and configuration can contain credentials and private evidence.
2. Verify and extract the new archive into its **own directory**; do not overwrite or copy an old venv. Select a different, absent data path. Run the new installer there. Repeating the install with the same runtime and lock preserves its receipt, environment and data. A changed lock/interpreter/version in a used release fails closed: make a fresh sibling release.
3. Before first launch, optionally import the operator-selected schema-2 snapshot. This is a byte-for-byte, no-clobber copy into the new private data directory; it never adopts, deletes or changes the old directory or its legacy marker. Only import a trusted local backup; basic schema and SQLite integrity checks do not authenticate its contents.

   ```text
   python -I -B packaging/deploy.py import-backup "<absolute path to the standalone backup>"
   ```

   An unchanged duplicate import before start is a no-op. A different existing or active database is never overwritten. Schema 1 and unknown schemas are not accepted by this helper. It does not copy a browser profile, adapter installation or `settings.json`. It **does** copy the full database: session rows (so existing unexpired cookies may remain valid), PIN hash, adapter enablement flags, queued jobs, pending approvals and evidence. A previously enabled adapter is not reset to a fresh-install default. Before taking a snapshot, use the original application's normal controls to disable inference and resolve any queued work that should not resume. Do not enable Ollama as an upgrade step. Because state is cloned, **never run the old and new instance simultaneously** or try to merge their state.
4. Start the new foreground launcher and verify its health version and expected history. If the upgrade is repeated after the new database has changed, rerun the installer only. Do not repeat the restore/import into live data.

## Rollback

Stop the new instance and keep the new tree/data separate for inspection. Select the original release, its original interpreter and the original undisturbed data path. Start with that release's supported **foreground** method on its supported OS. No SQL downgrades, file replacement, service rebinding or marker editing are required. Re-selecting the old pair is idempotent. New writes made after the cutover are not transferred back. Native Windows cannot be assumed to run the historical Linux launcher; the old release must be restarted on a platform it actually supports.

## Remove

From the stopped release, `.\uninstall.ps1` or `bash uninstall.sh` removes only its private path-bound, receipted venv. It keeps data by default; unmanaged environments and existing user-service files are untouched. Repeating a completed removal is harmless.

To erase data, explicitly set `SAMWISE_DATA_DIR` to the intended absolute path. Run the uninstaller with `--purge-data`, and type that exact path. For unattended use set `SAMWISE_CONFIRM_PURGE` to that exact string beforehand; clear it afterwards. Purge requires a private, matching marker and plain, recognized application files only. Foreign files, directories, links, legacy markers, unsafe paths and confirmation mismatches abort **before** venv removal. The presence of `samwise.db` is never purge authority. Protect old snapshots separately; uninstall cannot determine which historical backups you need.

## Systemd compatibility

On Linux `bash install.sh --print-systemd-unit` only renders a candidate unit to stdout. It does not install a unit, call `systemctl`, write startup configuration, or enable persistence. The old `--systemd` and `--recreate-venv` options are intentionally unsupported. Unit path support is narrower than foreground support: absolute POSIX paths composed of ASCII letters, digits, `/ . _ - & %` and interior spaces, with no trailing space or `..` component. Literal `%` is doubled for systemd specifiers. Quotes, backslashes, dollar signs, control characters and unsupported spellings fail closed for **both** release and data paths. See `docs/DEPLOY-013.md` for measured qualification and limitations.
