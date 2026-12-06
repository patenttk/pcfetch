# pcfetch — Patent Center exports into a shared folder

A command-line tool for a firm administrator. On a schedule it signs in to
USPTO Patent Center, downloads the **Applications** export and a window of the
**Correspondence** export, checks both, publishes them into a shared folder,
and prunes what that folder no longer needs.

It automates the job docketing staff otherwise do by hand: fetch the exports
every morning and put them somewhere everyone can see. Any program can read
the folder ([folder format](#the-folder)). Patent Toolkit reads it directly:
File → Import Patent Center Data… → Choose Folder….

pcfetch is not affiliated with, endorsed by, or supported by the USPTO. It
drives Patent Center's web pages as a person would, so when USPTO changes those
pages it stops working until it is updated. It comes with no warranty, and you
use it at your own risk: read the [disclaimer](#disclaimer) first.

## Disclaimer

pcfetch is provided "as is", without warranty of any kind, express or implied,
as the [MIT License](https://github.com/patenttk/pcfetch/blob/main/LICENSE) states. You use it entirely at your own risk. To
the fullest extent the law allows, its authors and copyright holders are not
liable for any claim, damage or other loss arising from its use or from its
failure to work, including:

- **Action by the USPTO.** You alone are responsible for complying with the
  USPTO's Terms of Use and any other rules that govern your account, including
  any limit on automated access. The authors are not responsible for any
  consequence of running this tool, including a warning, suspension, lockout
  or revocation of a USPTO account, or any other action the USPTO takes against
  you, your account or your firm.
- **Missing or wrong docket information.** pcfetch can fail, wholly or partly,
  without anyone noticing: Patent Center can change, be unavailable or return
  incomplete data, and a scheduled job can stop running. Nothing it publishes
  replaces checking Patent Center itself. The authors are not responsible for a
  missed deadline, an abandoned application, a lost right or any other loss
  that follows from relying on it.
- **Credentials and client information.** The machine that runs pcfetch holds
  the means to sign in to a USPTO account, and the exports and failure
  screenshots it handles contain client information. Securing that machine,
  those credentials and those files is your responsibility.

Nothing in this document is legal advice.

## The account

USPTO's [Terms of Use](https://www.uspto.gov/terms-use-uspto-websites) do not
mention scripts. They prohibit two things this tool could run into:

- **"Unusually high numbers of database accesses … whether generated manually
  or in an automated fashion."** Two downloads a day is nowhere near it. Do not
  extend this tool to fetch documents one by one.
- **Account sharing**, named as grounds for suspension, with a duty to keep the
  account confidential and to log off after each session. Accounts belong to
  one natural person.

So:

- **Use a sponsored support-staff account for a named person** — whoever would
  otherwise download these by hand. Sponsored staff need no ID.me
  verification.
- **Keep the secrets out of the config.** It holds references (`env:`,
  `file:`, `keyring:`, `command:`) and refuses a literal. Anyone who can read
  both the config and what it points at holds both sign-in factors, so lock
  down the server and the secret store accordingly.
- **Don't save a filtered view in that account.** The tool opens the
  Applications page bare so that every customer number is included, including
  ones added later. A saved default view would narrow every export.

Each run signs in fresh and signs out at the end, as the terms require. No
session is saved between runs.

## Install

Python 3.12 or newer, on a machine that can reach Patent Center and write to
the shared folder. Install **as the account the scheduler will run as**, into a
folder of its own. On a Mac, keep everything (the install, the config, the
state directory, any `file:` secrets) out of Documents, Desktop and Downloads:
macOS refuses background jobs access to those.

Install from PyPI, and start the config from
[`pcfetch.example.toml`](https://github.com/patenttk/pcfetch/blob/main/pcfetch.example.toml)
in the repository:

```bash
# macOS / Linux
python3.12 -m venv /opt/pcfetch/.venv
/opt/pcfetch/.venv/bin/pip install "pcfetch[keyring]"   # drop [keyring] if you won't use keyring: references
curl -fsSL -o /opt/pcfetch/pcfetch.toml \
  https://raw.githubusercontent.com/patenttk/pcfetch/main/pcfetch.example.toml   # then edit it
```

```powershell
# Windows
py -3.12 -m venv C:\pcfetch\.venv
C:\pcfetch\.venv\Scripts\pip install "pcfetch[keyring]"
curl.exe -fsSL -o C:\pcfetch\pcfetch.toml https://raw.githubusercontent.com/patenttk/pcfetch/main/pcfetch.example.toml
```

From a clone instead, install with `pip install ".[keyring]"` and copy the
example from the clone.

### The browser

**A run shows a browser window.** Patent Center refuses its scripts to a
headless browser (they come back HTTP 403 and the page stays blank), so
pcfetch opens a real window for the minute or two a run takes. The scheduled
job therefore needs a desktop to open it on: a logged-in session on a Mac or
Windows machine, or a virtual display on Linux (see
[Schedule it](#schedule-it)). `check` loads Patent Center and says whether it
served the browser.

| Platform | Use                                                                      | Setup                                                                                                   |
| -------- | ------------------------------------------------------------------------ | ------------------------------------------------------------------------------------------------------- |
| Windows  | Microsoft Edge, usually already installed and kept up to date by Windows | `[browser] channel = "msedge"`                                                                          |
| macOS    | Google Chrome, if it is installed; otherwise Playwright's Chromium       | `channel = "chrome"`, or `playwright install chromium`                                                  |
| Linux    | Playwright's Chromium, in a virtual display                              | `playwright install chromium`; once as root, `playwright install-deps chromium` and `apt install xvfb` |

Playwright's own Chromium is downloaded **per user account**. A copy the
administrator installed is not there for a service account, so run
`playwright install chromium` (from the venv's `bin` or `Scripts` folder) as
the account the scheduler uses. After upgrading pcfetch, run it again: each
Playwright release expects its own browser build.

### The verification code

USPTO calls the authenticator-app method **Mobile Authenticator**. When
enrolling it, choose "can't scan the code?" (or similar) to reveal the key,
store that key with the password (next section), and scan the QR code with a
phone too if a person should be able to sign in by hand. `pcfetch totp` prints
the current code so you can compare it with the phone. Okta Verify and
FastPass are never used: they answer on a device, not with a code.

### Store the password and the key in the keychain

The example config reads both secrets from the operating system's credential
store (the macOS Keychain, or the Windows Credential Manager) through
`keyring:` references:

```toml
[account]
username    = "docketing@firm.example"
password    = "keyring:pcfetch/docketing@firm.example"
totp_secret = "keyring:pcfetch-totp/docketing@firm.example"
```

A reference is `keyring:SERVICE/USERNAME`. The service names are yours to
choose, as long as the config and the keychain agree; the username is the
USPTO account's.

1. **Work as the account the scheduler runs as.** Keychain entries belong to
   one user account, so entries you store as yourself are not there for the
   scheduled job. On Windows, open a shell as it:
   `runas /user:FIRM\svc-pcfetch powershell`. On a Mac, sign in as that user,
   because the entries go in its login keychain.

2. **Check that the account has a credential store:**

   ```bash
   /opt/pcfetch/.venv/bin/keyring --list-backends
   ```

   You want `macOS.Keyring` or `Windows.WinVaultKeyring` in the list. If it
   shows only `fail` and `chainer`, there is no store to use: use `file:` or
   `command:` references instead. That is usual on a Linux server, and a
   systemd service cannot reach a desktop's keyring even where this lists
   `SecretService`.

3. **Store the password.** `keyring set` asks for it and does not show what
   you type:

   ```bash
   /opt/pcfetch/.venv/bin/keyring set pcfetch docketing@firm.example
   ```

4. **Store the key** from enrolling Mobile Authenticator. Paste it as the
   setup screen shows it; spaces and lower case are fine:

   ```bash
   /opt/pcfetch/.venv/bin/keyring set pcfetch-totp docketing@firm.example
   ```

   On Windows the command is `C:\pcfetch\.venv\Scripts\keyring`.

5. **Check both without displaying them.** `pcfetch totp` should print the
   code the phone shows, and `check` (next section) resolves the password.
   Don't use `keyring get` to check: it prints the secret on screen.

To replace an entry (a new password, a re-enrolled authenticator), run the
same `keyring set` again as that account. `keyring del pcfetch
docketing@firm.example` removes one.

- **macOS:** a launch agent reads the login keychain while the account is
  logged in (see [launchd](#macos-launchd)). Python created the entries, so
  Python reads them without asking. If macOS ever asks whether Python may use
  one (after Python is upgraded or the venv is rebuilt, say), choose **Always
  Allow**. A scheduled run cannot answer that prompt, so after an upgrade run
  `pcfetch check` by hand once. A login keychain set to lock after sleep or
  inactivity is locked when the job runs.
- **Windows:** the entries are listed in Credential Manager → Windows
  Credentials as `pcfetch` and `pcfetch-totp`. A scheduled task can read them
  only if it stores the account's password, as the task [below](#windows-task-scheduler)
  does.

### Check it

```bash
/opt/pcfetch/.venv/bin/pcfetch --config /opt/pcfetch/pcfetch.toml check
```

Run `check` as the scheduler's account. It resolves every secret (printing
none of them), tests that both folders are writable, starts the browser the
way a run will, and loads Patent Center in it (without signing in) to confirm
Patent Center serves that browser. Then run `probe` to watch a full run.

## Commands

| Command             | Does                                                                                                                                          |
| ------------------- | --------------------------------------------------------------------------------------------------------------------------------------------- |
| `run`               | Fetch, check, publish, prune, report. What the scheduler calls.                                                                               |
| `plan`              | The next correspondence window and what would be pruned. No browser, no writes.                                                               |
| `prune [--dry-run]` | Apply the retention policy now.                                                                                                               |
| `check`             | Validate the config, resolve every secret (printing none), test both folders, start the browser and load Patent Center in it.                 |
| `probe [--pause]`   | Every step in a visible browser. Downloads go to `state/probe/` and are not published. `--pause` opens the Playwright inspector at each step. |
| `totp`              | Print the current verification code.                                                                                                          |

`--config PATH` comes before the command (`pcfetch --config /opt/pcfetch/pcfetch.toml run`);
without it the tool reads `$PCFETCH_CONFIG`, then `./pcfetch.toml`. Exit
status: `0` success, `1` the run failed, `2` the config, a secret or the
browser is unusable.

## Schedule it

Use the operating system's scheduler. The schedulers below survive reboots,
run as a service account, and catch up a run missed while the machine was
asleep or off. pcfetch handles the rest: a lock file makes an overlapping
start a no-op, and each correspondence window starts where the last one ended,
so a missed day is fetched by the next run.

Once a day, early in the morning after USPTO's overnight load, is enough.

After setting any of these up, **start the job once through the scheduler**
and read `state/last_run.json`. A command that works in a terminal can still
fail under the scheduler (a different account, environment or permissions),
and only a run the scheduler started proves otherwise.

### macOS: launchd

Save as `~/Library/LaunchAgents/org.example.pcfetch.plist`. A launch agent runs
while its user is logged in, which is what gives it the user's keychain for
`keyring:` references:

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>org.example.pcfetch</string>
  <key>ProgramArguments</key>
  <array>
    <string>/opt/pcfetch/.venv/bin/pcfetch</string>
    <string>--config</string><string>/opt/pcfetch/pcfetch.toml</string>
    <string>run</string>
  </array>
  <key>StartCalendarInterval</key>
  <dict><key>Hour</key><integer>6</integer><key>Minute</key><integer>17</integer></dict>
  <key>StandardErrorPath</key><string>/opt/pcfetch/state/launchd.log</string>
</dict>
</plist>
```

```bash
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/org.example.pcfetch.plist
launchctl kickstart -k gui/$(id -u)/org.example.pcfetch    # run it now
```

A Mac that was asleep at 6:17 runs the job when it wakes; cron would skip it.
Keep it a launch agent, with the account logged in: the browser window needs
that account's desktop, and `keyring:` references need its unlocked keychain.
A launch daemon has neither.

### Windows: Task Scheduler

In PowerShell, as an administrator:

```powershell
$cred     = Get-Credential -Message "The account pcfetch runs as"
$action   = New-ScheduledTaskAction -Execute "C:\pcfetch\.venv\Scripts\pcfetch.exe" `
              -Argument "--config C:\pcfetch\pcfetch.toml run" -WorkingDirectory "C:\pcfetch"
$trigger  = New-ScheduledTaskTrigger -Daily -At 6:17am
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew `
              -ExecutionTimeLimit (New-TimeSpan -Hours 1)
Register-ScheduledTask -TaskName "pcfetch" -Action $action -Trigger $trigger -Settings $settings `
  -User $cred.UserName -Password $cred.GetNetworkCredential().Password
Start-ScheduledTask -TaskName "pcfetch"    # run it now
```

- `-StartWhenAvailable` runs a start that was missed while the machine was off.
- The task stores the account's password. A task set to "Do not store
  password" can reach only the local computer, so it cannot write to the
  share.
- Put the shared folder in the config as a UNC path
  (`\\server\share\patent-center`), not a mapped drive letter: a scheduled
  task does not get the interactive user's mapped drives.
- To run `check`, `totp` or `playwright install` as that account, open a shell
  as it: `runas /user:FIRM\svc-pcfetch powershell`.
- The browser opens a window. If a run the task starts fails where one started
  from your own session works, set the task to **Run only when user is logged
  on** (Task Scheduler, the task's General tab) and keep the account signed in.

### Linux: systemd

A server has no display for the browser's window, so the run gets a virtual
one from Xvfb (`apt install xvfb`, or your distribution's package):

```ini
# /etc/systemd/system/pcfetch.service
[Unit]
Description=Fetch Patent Center exports
Wants=network-online.target
After=network-online.target

[Service]
Type=oneshot
User=pcfetch
ExecStart=/usr/bin/xvfb-run -a /opt/pcfetch/.venv/bin/pcfetch --config /opt/pcfetch/pcfetch.toml run
```

```ini
# /etc/systemd/system/pcfetch.timer
[Unit]
Description=Fetch Patent Center exports daily

[Timer]
OnCalendar=*-*-* 06:17
Persistent=true

[Install]
WantedBy=timers.target
```

```bash
sudo systemctl enable --now pcfetch.timer
sudo systemctl start pcfetch.service      # run it now
```

`Persistent=true` runs a start that was missed while the machine was off.

### cron

Fine on an always-on Linux server. On a Mac use launchd instead: cron skips
runs while the machine sleeps.

```cron
17 6 * * * /usr/bin/xvfb-run -a /opt/pcfetch/.venv/bin/pcfetch --config /opt/pcfetch/pcfetch.toml run
```

### Know when it stops

Set `[notify] heartbeat_url` to a dead-man's switch (healthchecks.io, Better
Stack, Cronitor…). A fetcher that has stopped running looks exactly like a
quiet week from every seat; only the missing ping shows the difference.

## The folder

What lands there, and what a program reading it can rely on:

| File                                             | When                                                                                                          |
| ------------------------------------------------ | ------------------------------------------------------------------------------------------------------------- |
| `ApplicationsByCustomer-MM-DD-YYYY_HH_MM_SS.xml` | Every run. Patent Center's own name; its timestamp is when Patent Center made the export, in US Eastern time. |
| `outgoingCorrespondence-YYYY-MM-DD_HHMMSS.xml`   | Every run whose window holds any correspondence. Patent Center calls every one `outgoingCorrespondence.xml`.  |
| `.pcfetch-status.json`                           | Every run: last success, what was published and pruned, any problems. Not an export.                          |

- **Files appear whole.** Each is written under a hidden partial name (starting
  with a dot, not ending `.xml`) and renamed into place, so a reader scanning
  mid-copy sees nothing rather than half a file.
- **A correspondence file covers its earliest image date through its modified
  time.** The modified time is the download time, and the window always ends on
  the download day, so a reader can take that span as covered. A sync client or
  copy that restamps files breaks that silently.

### Correspondence windows

- **Every window ends today**, so that the span above is true. A window ending
  earlier would claim days it never asked about.
- The next window **starts a day before the last one ended**, so a missed run is
  caught up next time, up to the 90 days Patent Center's filter reaches. Older
  days are reported (log, status file) as a gap nobody can now fill.
- **Once a month the window starts on the 1st of the previous month**, giving
  one file that contains the whole month. The daily files inside it are then
  pruned, so a reader opening the folder for the first time reads ~18 monthly
  files instead of ~550 daily ones.
- **Empty windows are recorded but not published.** An empty file tells a reader
  nothing it can use.
- **A download whose dates don't match the request is refused.** The tool reads
  the request the page actually sent and checks every row's image date.

### Pruning

**Only files this tool published are ever deleted.** A file dropped into the
folder by hand is never touched. Within its own files:

- **Applications:** the newest `keep` (default 1) are kept per customer number.
  An older export is kept while it is the newest for any customer it lists.
- **Correspondence:** a file goes when its window ended more than
  `retention_months` (default 18) ago. It also goes when another file's window
  contains its window **and** that file lists every document it does. If
  Patent Center has dropped a document, the smaller file is kept and the run
  warns.
- An unreadable file is kept, never guessed about.

## When a run fails

- Look at `state/pcfetch.log`, `state/last_run.json` and, for a browser
  failure, `state/failures/<time>/` (a screenshot and the page's HTML; the
  newest 10 are kept). **These show client matters; keep `state/` private.**
- A refused password or code is **never retried in the same run**, since
  retries are how an unattended job locks an account. Fix the cause, then run
  again.
- Patent Center sometimes shows a blank page; the tool reloads it, at most
  twice per step, before giving up.
- When Patent Center changes a label, every selector is in one block at the
  top of `pcfetch/driver.py`. Run `probe --pause` to see the page.

## Development

```bash
python3.12 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest
.venv/bin/ruff check . && .venv/bin/ruff format --check .
```

The suite starts no browser (playwright isn't even installed for it).

### Releasing

Set `__version__` in `pcfetch/__init__.py`, commit it on `main`, then tag that
commit and push the tag:

```bash
git tag v0.1.0 && git push origin v0.1.0
```

`.github/workflows/publish.yml` lints, tests and builds the tagged commit,
refuses a tag that is not on `main` or does not match the version built, and
publishes to PyPI with trusted publishing (no token is stored). Running the
workflow by hand (Actions → Publish → Run workflow) publishes to TestPyPI
instead.
