# Stevens Assistant: the line in Aaron's email, pasted into the Run box (Win+R), runs this file:
#
#   powershell -NoExit -NoProfile -ExecutionPolicy Bypass -c "$address='<his address>';irm https://raw.githubusercontent.com/AaronCarney/stevens-assistant-install/main/install.ps1|iex"
#
# The line sets his mail address in `$address`, which this file reads, so that the address is not
# in this public file. `-NoExit` keeps the window open once the install ends, so he can read its
# last line.
#
# It puts Git, Node, uv and Claude Code on the laptop where each is missing, gets the assistant's
# files into %LOCALAPPDATA%\StevensAssistant\app (a clone, or an update of the files already there),
# and runs the installer, `python -m stevens_setup install-all`, which does the rest and ends with
# done or what failed. Each step here shows one line in the installer's own form: `<step>: done`,
# `<step>: skipped` where it was already in place, or `<step>: failed: <what is wrong>`. A plain line
# before each long step says what is happening. One install runs at a time, and each program it runs
# but the installer itself is ended once it has run too long.
#
# Where the install stops on a failure, here or inside the installer, or finishes with a step that
# failed, it hands the failure to Claude Code (Aaron, 2026-12-25 about 11:30): `Get-HandoffBlock`
# writes what failed, the command and its last output, and the limits Claude Code works within to
# %LOCALAPPDATA%\StevensAssistant\install-help.txt, and puts it on the clipboard. The window's last
# line tells him to paste it into Claude Code in the Claude app, which needs no `claude` on PATH, or,
# where the clipboard fails, to open that file. Only common problems with an obvious remedy are
# handled here; the rest is Claude Code's (Aaron, 2026-12-25 about 14:15). Each step's output is kept
# in %LOCALAPPDATA%\StevensAssistant\install-logs\<step>.txt.
#
# Everything runs inside `& { }`, and nothing calls `exit`, because `iex` runs this in the window
# the line opened: `exit` would end it before he could read what failed. The client ID and tenant
# ID below are not secrets: the client ID shows in every sign-in address, and without his address
# they name no one.

& {
    $clientId = 'd9bab003-cd3c-4d49-bcde-87f775a72409'
    $tenant = 'a4450a02-2506-4a11-9282-90619c9883c5'
    $repository = 'https://github.com/AaronCarney/stevens-assistant-install.git'
    $root = Join-Path $env:LOCALAPPDATA 'StevensAssistant'
    $app = Join-Path $root 'app'
    $separator = if ($env:OS -eq 'Windows_NT') { ';' } else { ':' }
    $logs = Join-Path $root 'install-logs'
    $help = Join-Path $root 'install-help.txt'
    # Each step reached, in the order run, with done, skipped, failed or not finished; the last
    # command a step ran; the cause where the last program run could not be started or ran too long,
    # and whether one ran too long; which step logs were started in this run; whether the installer was
    # started; and, where it finished with failed steps, a line for each. A hashtable, so the functions
    # below can add to it.
    $record = @{ Steps = @(); Command = $null; Cause = $null; TooLong = $false; Logged = @{}; Installer = $false; WentOn = @() }
    # What the installer keeps of each failure, whole.
    $failure = Join-Path $root 'install-failure.txt'
    # A minute, in seconds, for the time limits below.
    $minute = 60
    # The code .NET gives an error where another window holds the file (ERROR_SHARING_VIOLATION).
    $sharingViolation = -2147024864

    function Test-Program([string] $name) {
        [bool] (Get-Command $name -CommandType Application -ErrorAction SilentlyContinue)
    }

    function Add-ToPath([string[]] $folders) {
        foreach ($folder in $folders) {
            if ($folder) { $env:PATH = $env:PATH + $separator + $folder }
        }
    }

    # The folders Git's and Node's own installers use, which a window opened before the install lacks.
    function Add-InstalledToPath {
        Add-ToPath @((Join-Path $env:ProgramFiles 'Git\cmd'), (Join-Path $env:ProgramFiles 'nodejs'))
    }

    # The assistant needs Node 20 or later.
    function Test-Node {
        try { "$(node --version)" -match '^v(\d+)\.' -and [int] $Matches[1] -ge 20 } catch { $false }
    }

    # Older Claude desktop apps put an alias, Claude.exe, in WindowsApps, which is not Claude Code.
    function Test-ClaudeCode {
        if (Test-Path -LiteralPath (Join-Path $env:USERPROFILE '.local\bin\claude.exe')) { return $true }
        $found = @(Get-Command 'claude' -All -CommandType Application -ErrorAction SilentlyContinue | ForEach-Object { $_.Source })
        [bool] ($found -notmatch '[\\/]Microsoft[\\/]WindowsApps[\\/]')
    }

    # A step's line, `<step>: done` or `<step>: skipped`, which the handoff's list of steps keeps.
    function Write-Step([string] $step, [string] $state) {
        $record.Steps += "${step}: $state"
        Write-Host "${step}: $state"
    }

    function Get-StepLog([string] $step) { Join-Path $logs "$step.txt" }

    # Adds lines to the step's log, which is started afresh the first time a step writes to it in a
    # run. A log that cannot be written is left out; the window still shows each line. It writes
    # nothing to the pipeline, so Install-Winget's answer stays its own.
    function Add-StepLog([string] $step, [string[]] $lines) {
        try {
            $log = Get-StepLog $step
            if (-not $record.Logged[$step]) {
                $null = New-Item -ItemType Directory -Force -Path $logs -ErrorAction Stop
                $null = New-Item -ItemType File -Force -Path $log -ErrorAction Stop
                $record.Logged[$step] = $true
            }
            Add-Content -LiteralPath $log -Value $lines -Encoding UTF8 -ErrorAction Stop
        } catch { }
    }

    # A command as he or Claude Code can run it in PowerShell: each part that is not plain is quoted,
    # with any `'` in it doubled, and so is each of the four typographic marks, U+2018 to U+201B, that
    # PowerShell reads as a `'`.
    function Format-Command([string[]] $parts) {
        $quoted = foreach ($part in $parts) {
            if ($part -match '^[\w.:\\/@=+~-]+$') { $part } else { "'" + ($part -replace "['\u2018-\u201B]", '$0$0') + "'" }
        }
        @($quoted) -join ' '
    }

    # Runs the installer and gives each line it prints, standard error included, as it comes.
    # $LASTEXITCODE is the program's, as when it runs alone. PowerShell throws where Windows refuses
    # to start it and leaves the code of the program before it: the reason is then given as a line and
    # kept in $record.Cause, and $LASTEXITCODE is 1. The installer writes UTF-8, which Windows
    # PowerShell 5.1 would read in the console's old code page, so the window reads UTF-8 while it runs
    # and is then left as it was.
    function Invoke-Program([string] $program, [string[]] $arguments) {
        $record.Cause = $null
        $encoding = [Console]::OutputEncoding
        [Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
        try {
            & $program @arguments 2>&1 | ForEach-Object {
                # 5.1 may give an empty line on standard error as this type's name.
                if ("$_" -eq 'System.Management.Automation.RemoteException') { '' } else { "$_" }
            }
        } catch {
            # The inner error is Windows' own reason; the outer adds this script's line to it.
            $reason = if ($_.Exception.InnerException) { $_.Exception.InnerException.Message } else { $_.Exception.Message }
            $record.Cause = "$program could not be started: $reason"
            $global:LASTEXITCODE = 1
            $record.Cause
        } finally {
            [Console]::OutputEncoding = $encoding
        }
    }

    # Runs a step's program and gives its exit code. One still running after $minutes is ended, with
    # all it started. Its output is kept in the step's log and shown in the window once it ends,
    # without the frames of winget's spinner and progress bar, which would fill the log's last lines.
    function Invoke-Logged([string] $step, [string] $program, [string[]] $arguments, [int] $minutes = 15) {
        $record.Command = Format-Command (@($program) + $arguments)
        $record.Cause = $null
        $record.TooLong = $false
        Add-StepLog $step "> $($record.Command)"
        $printed = (Join-Path $logs 'printed.txt'), (Join-Path $logs 'errors.txt')
        # Start-Process joins its arguments with spaces and quotes none.
        $line = @(foreach ($argument in $arguments) { if ($argument -match '\s') { "`"$argument`"" } else { $argument } }) -join ' '
        try {
            $run = Start-Process -FilePath $program -ArgumentList $line -NoNewWindow -PassThru -RedirectStandardOutput $printed[0] -RedirectStandardError $printed[1] -ErrorAction Stop
        } catch {
            $record.Cause = "$program could not be started: $($_.Exception.Message)"
            Add-StepLog $step $record.Cause
            return 1
        }
        # Windows PowerShell 5.1 gives the exit code only where the handle was read.
        $null = $run.Handle
        Wait-Process -InputObject $run -Timeout ($minutes * $minute) -ErrorAction SilentlyContinue
        $ended = $run.HasExited
        if (-not $ended) { $null = taskkill /PID $run.Id /T /F 2>&1 }
        $frame = '^\s*([-\\|/]|[\u2580-\u259F]+[\s\d.,%/KMGTB]*)\s*$'
        foreach ($text in Get-Content -LiteralPath $printed -Encoding UTF8 -ErrorAction SilentlyContinue) {
            if ($text -match $frame) { continue }
            Add-StepLog $step $text
            Write-Host $text
        }
        Remove-Item -LiteralPath $printed -Force -ErrorAction SilentlyContinue
        if ($ended) { return $run.ExitCode }
        $record.TooLong = $true
        $record.Cause = "this is taking too long: $program was still running after $minutes minutes, so it was ended. Restart the laptop, then press Win+R and paste the line from Aaron's email again."
        1
    }

    # The block Claude Code is given: what failed, the command, its last output and the limits. It
    # writes nothing to the pipeline but the block's text.
    function Get-HandoffBlock([string] $step, [string] $problem, [string] $command, [string[]] $tail, [string] $tailFrom) {
        $lines = if ($record.WentOn) {
            'The Stevens Assistant install on this Windows laptop finished, but some of its steps failed. Find out why and fix it, within the limits at the end of this text.',
            '',
            'Where it stopped: it did not. The install finished, but these steps failed:'
            foreach ($line in $record.WentOn) { "  $line" }
        } else {
            'The Stevens Assistant install on this Windows laptop stopped before it finished. Find out why and fix it, within the limits at the end of this text.',
            '',
            "Where it stopped: ${step}: $problem"
        }
        $lines = @($lines) + @(
            "The command that failed: $(if ($command) { $command } else { 'none; the step stopped on a check of its own.' })",
            '',
            'The steps, in the order they ran:')
        $lines += foreach ($line in $record.Steps) { "  $line" }

        $lines += ''
        if ($tail) {
            $lines += $tailFrom
            $lines += foreach ($line in $tail) { "  $line" }
        } else {
            $lines += 'No output was kept for this step.'
        }
        if ($record.Installer -and (Test-Path -LiteralPath $failure)) {
            $lines += "What the installer kept of each failure, from ${failure}:"
            $lines += try { Get-Content -LiteralPath $failure -Encoding UTF8 -ErrorAction Stop | ForEach-Object { "  $_" } } catch { '  could not be read' }
        }
        $report = Join-Path $root 'install-report.txt'
        $setupLog = Join-Path $root 'core\setup\setup.log'
        $lines += "The installer's report: $(if (Test-Path -LiteralPath $report) { $report } else { "not written ($report)" })"
        $lines += "The installer's log: $(if (Test-Path -LiteralPath $setupLog) { $setupLog } else { "not written ($setupLog)" })"

        $where = if (Test-Path -LiteralPath (Join-Path $app '.git')) { "the working copy at $app." }
            else { 'not on this laptop. It is at https://github.com/AaronCarney/stevens-assistant-install.' }
        $uvFolder = Join-Path $env:USERPROFILE '.local\bin'
        $lines += '',
            "Where the code is: $where",
            "About the assistant: Stevens Assistant is Stevens's assistant for his Microsoft 365 mail. A core program runs on this laptop, started at logon, and Claude Code sessions reach it through a relay. The line in Aaron's email (Win+R) runs install.ps1 from https://github.com/AaronCarney/stevens-assistant-install, which:",
            "  1. where Git or Node is missing and winget is too, installs winget with Microsoft's Repair-WinGetPackageManager;",
            "  2. installs Git, and Node 20 or later, with winget where each is missing;",
            "  3. where uv is missing, installs uv 0.14.0 with its own installer, into $uvFolder;",
            "  4. where Claude Code is missing, installs it with its own installer, into $uvFolder;",
            "  5. clones the assistant's code into $app, or updates the clone already there: where something newer is there, changes made to it are put in a git stash first;",
            "  6. runs the installer, uv run --python 3.13 python -m stevens_setup install-all, from $(Join-Path $app 'src'), which checks the laptop, installs the core's packages (uv sync, npm ci), the PowerShellGet and Exchange Online modules, writes core.toml, registers its link scheme, makes its shortcuts and logon task, starts the core, adds the secretary skill to Claude Code, signs Claude Code in to claude.ai, opens the dashboard, and signs in to Microsoft.",
            "  Its folders, all in ${root}: app (the code), core (the running core, its settings, and setup\setup.log) and work. The installer's report is install-report.txt there, and each step's output here is in install-logs.",
            '',
            'Limits: keep to these while you work.',
            "- Change only Stevens's own Windows account and the assistant's folders.",
            '- Do not use administrator rights, and do not ask him for them. The installer itself asks, through Windows, to install Git, Node and its PowerShell modules.',
            '- Make no change to his Microsoft 365 tenant or his mailbox.',
            "- Delete nothing outside the assistant's folders.",
            '- Ask him before you run each command.',
            "- Once it is fixed, tell him to press Win+R and paste the line from Aaron's email again."
        $lines -join "`r`n"
    }

    # Saves the block to install-help.txt, copies it, and shows the last line: what Stevens does
    # next, after $lead where it is given. Where the step asks him to paste the line again, the
    # handoff is only for if it stops again. Nothing here may throw: the last line always shows.
    function Write-Handoff([string] $lead, [string] $step, [string] $problem, [string] $command, [string[]] $tail, [string] $tailFrom, [switch] $again) {
        $block = try { Get-HandoffBlock $step $problem $command $tail $tailFrom } catch { "The Stevens Assistant install on this Windows laptop stopped at ${step}: $problem. The details could not be gathered: $($_.Exception.Message)" }
        $saved = try {
            $null = New-Item -ItemType Directory -Force -Path $root -ErrorAction Stop
            Set-Content -LiteralPath $help -Value $block -Encoding UTF8 -ErrorAction Stop
            $true
        } catch { $false }
        $copied = try { Set-Clipboard -Value $block -ErrorAction Stop; $true } catch { $false }
        $show = $null
        $fix = 'Something went wrong that the install could not fix.'
        $paste = 'into Claude Code in the Claude app, then press Enter'
        if ($copied) {
            $next = if ($again) { "If it stops again, paste the copied details $paste." } else { "$fix The details are copied: paste them $paste." }
        } elseif ($saved) {
            $next = if ($again) { "If it stops again, open this file and paste its text ${paste}: $help" } else { "$fix Open this file and paste its text ${paste}: $help" }
        } else {
            $next = if ($again) { "If it stops again, copy the text below $paste." } else { "$fix Copy the text below $paste." }
            $show = $block
        }
        Write-Host $(if ($lead) { "$lead $next" } else { $next })
        if ($show) { Write-Host $show }
    }

    # A stop inside this file: the step's failure line, then the handoff. $command is the one that
    # failed where it is not the last program a step ran. Where that program could not be started,
    # or ran too long, that is the problem, not the exit code its step saw.
    function Stop-Install([string] $step, [string] $problem, [switch] $again, [string] $command) {
        if ($record.Cause) { $problem = $record.Cause; $again = $record.TooLong }
        $record.Steps += "${step}: failed"
        Write-Host "${step}: failed: $problem"
        if (-not $command) { $command = $record.Command }
        $tail = $null
        $tailFrom = $null
        if ($record.Logged[$step]) {
            $log = Get-StepLog $step
            $tail = try { @(Get-Content -LiteralPath $log -Tail 40 -Encoding UTF8 -ErrorAction Stop) } catch { $null }
            $tailFrom = "The last 40 lines of this step's output, from ${log}:"
        }
        Write-Handoff "The install stopped: $step failed. Nothing more was changed." $step $problem $command $tail $tailFrom -again:$again
    }

    Write-Host 'Installing Stevens Assistant.'

    # His address comes from the line that ran this file; `& { }` sees the caller's variables.
    if ("$address" -notmatch '^[^@\s]+@[^@\s]+\.[^@\s]+$') {
        Write-Host "The install stopped: the line that started it gives no mail address. Paste the line from Aaron's email again."
        return
    }

    # winget, which installs Git and Node, where it is missing (Aaron, 2026-12-25 about 11:40: "if he
    # doesn't have Winget, we install it for him"), by Microsoft's own repair command, for his account
    # (learn.microsoft.com/windows/package-manager/winget). It is most often there but off this
    # window's PATH, so that is tried first. Returns whether the install may go on.
    function Install-Winget {
        Add-ToPath @(Join-Path $env:LOCALAPPDATA 'Microsoft\WindowsApps')
        if (Test-Program 'winget') { Write-Step 'winget' 'skipped'; return $true }
        Write-Host 'Installing winget, the part of Windows that installs Git and Node. This can take some minutes.'
        $repair = '$ErrorActionPreference = ''Stop''; $ProgressPreference = ''SilentlyContinue''; ' +
            'Install-PackageProvider -Name NuGet -Scope CurrentUser -Force; ' +
            'Install-Module -Name Microsoft.WinGet.Client -Repository PSGallery -Scope CurrentUser -Force; ' +
            'Repair-WinGetPackageManager'
        $code = Invoke-Logged 'winget' 'powershell' @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-Command', $repair)
        if ($code -ne 0) {
            Stop-Install 'winget' "Microsoft's repair of winget ended with exit code $code."
            return $false
        }
        if (-not (Test-Program 'winget')) {
            Stop-Install 'winget' 'winget was installed, but this window cannot find it. Close this window, press Win+R and paste the line from Aaron''s email again.' -again -command 'Get-Command winget'
            return $false
        }
        Write-Step 'winget' 'done'
        $true
    }

    # One git command on the assistant's files. A failure is the step's, and gives $false.
    $filesStep = "the assistant's files"
    function Invoke-Git([string] $name, [string[]] $arguments) {
        $code = Invoke-Logged $filesStep 'git' $arguments
        if ($code -eq 0) { return $true }
        Stop-Install $filesStep "git $name ended with exit code $code."
        $false
    }

    # The assistant's files: a clone where there are none, and otherwise the newest commit. Where
    # nothing is new, the files stay as they are, so that a fix of Claude Code's stays in use; where
    # something is, its edits go into a git stash first. Returns whether the install may go on.
    function Update-Files {
        # Git writes its index last, so a clone without one never finished, and is made again.
        if (-not (Test-Path -LiteralPath (Join-Path $app '.git\index'))) {
            if (Test-Path -LiteralPath $app) {
                try { Remove-Item -LiteralPath $app -Recurse -Force -ErrorAction Stop } catch {
                    Stop-Install $filesStep "the unfinished files could not be deleted: $($_.Exception.Message)" -command (Format-Command @('Remove-Item', '-LiteralPath', $app, '-Recurse', '-Force'))
                    return $false
                }
            }
            return Invoke-Git 'clone' @('clone', '--quiet', $repository, $app)
        }
        # No other install runs, so a lock is one that a closed window left.
        Remove-Item -LiteralPath (Join-Path $app '.git\index.lock') -Force -ErrorAction SilentlyContinue
        if (-not (Invoke-Git 'fetch' @('-C', $app, 'fetch', '--quiet', $repository, 'main'))) { return $false }
        if ((Invoke-Logged $filesStep 'git' @('-C', $app, 'merge-base', '--is-ancestor', 'FETCH_HEAD', 'HEAD')) -eq 0) { return $true }
        # The files may be too broken, or too old, for this to work, so its failure stops nothing.
        $code = Invoke-Logged $filesStep 'uv' @('run', '-q', '--no-project', '--python', '3.13', '--directory', (Join-Path $app 'src'), 'python', '-m', 'stevens_setup', 'stop')
        if ($code -ne 0) { Add-StepLog $filesStep "The assistant could not be stopped (exit code $code). The install goes on." }
        # He has no name set for git, which a stash needs.
        if (-not (Invoke-Git 'stash' @('-C', $app, '-c', 'user.name=Stevens Assistant', '-c', 'user.email=install@localhost', 'stash', 'push', '--quiet', '--message', 'kept by install.ps1'))) { return $false }
        Invoke-Git 'reset' @('-C', $app, 'reset', '--hard', '--quiet', 'FETCH_HEAD')
    }

    # One install at a time: this file stays open, shared with no one, until the run ends, and Windows
    # closes it where the window is closed. Only its being held by another window stops the install.
    $lock = $null
    try {
        $null = New-Item -ItemType Directory -Force -Path $root -ErrorAction Stop
        $lock = [IO.File]::Open((Join-Path $root 'install.lock'), 'OpenOrCreate', 'ReadWrite', 'None')
    } catch {
        if ($_.Exception.InnerException.HResult -eq $sharingViolation) {
            Write-Host 'The install is already running in another window. Let that one finish, and close this one.'
            return
        }
    }
    try {
        # Git, which fetches the assistant's files, and Node, which it runs on, each by winget's normal
        # install (Aaron, 2026-12-25 about 14:15), which asks for an administrator through Windows.
        # Not `--silent`, under which Node's installer may fail without asking.
        Add-InstalledToPath
        $wingetReady = $false
        foreach ($package in @(
                @{ Name = 'Git'; Id = 'Git.Git'; Use = "fetches the assistant's files"; Test = { Test-Program 'git' } },
                @{ Name = 'Node'; Id = 'OpenJS.NodeJS.LTS'; Use = 'the assistant runs on'; Test = { Test-Node } })) {
            $name = $package.Name
            if (& $package.Test) { Write-Step $name 'skipped'; continue }
            if (-not $wingetReady) {
                if (-not (Install-Winget)) { return }
                $wingetReady = $true
            }
            Write-Host "Installing $name, which $($package.Use). This can take some minutes."
            Write-Host "Windows may ask whether to allow $name to make changes to this laptop. Choose Yes."
            $code = Invoke-Logged $name 'winget' @('install', '--id', $package.Id, '--exact', '--source', 'winget', '--accept-package-agreements', '--accept-source-agreements') -minutes 20
            Add-InstalledToPath
            # winget also ends with a code of its own where the package was already there.
            if (& $package.Test) { Write-Step $name 'done'; continue }
            if ($code -ne 0) {
                Stop-Install $name "winget could not install $name (exit code $code). If you chose No when Windows asked about $name, paste the line from Aaron's email again and choose Yes." -again
            } else {
                Stop-Install $name "$name was installed, but this window cannot find it. Close this window, press Win+R and paste the line from Aaron's email again." -again -command "Get-Command $($name.ToLower())"
            }
            return
        }

        # uv: the installer runs under uv. Its own installer runs in a separate PowerShell, so that
        # anything it does to its session cannot close this window. Pinned by its URL to 0.14.0, the
        # version tested on Windows.
        if (Test-Program 'uv') {
            Write-Step 'uv' 'skipped'
        } else {
            Write-Host "Installing uv, which runs the assistant's installer. This can take some minutes."
            $code = Invoke-Logged 'uv' 'powershell' @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-Command', 'irm https://astral.sh/uv/0.14.0/install.ps1 | iex')
            if ($code -ne 0) {
                Stop-Install 'uv' "the uv installer ended with exit code $code."
                return
            }
            Add-ToPath @(Join-Path $env:USERPROFILE '.local\bin')
            if (-not (Test-Program 'uv')) {
                Stop-Install 'uv' 'uv was installed, but this window cannot find it. Close this window, press Win+R and paste the line from Aaron''s email again.' -again -command 'Get-Command uv'
                return
            }
            Write-Step 'uv' 'done'
        }

        # Claude Code: the assistant works through it. Its own installer runs as uv's does.
        if (Test-ClaudeCode) {
            Write-Step 'Claude Code' 'skipped'
        } else {
            Write-Host 'Installing Claude Code, which the assistant works with. This can take some minutes.'
            $code = Invoke-Logged 'Claude Code' 'powershell' @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-Command', 'irm https://claude.ai/install.ps1 | iex')
            if ($code -ne 0) {
                Stop-Install 'Claude Code' "the Claude Code installer ended with exit code $code."
                return
            }
            Add-ToPath @(Join-Path $env:USERPROFILE '.local\bin')
            if (-not (Test-ClaudeCode)) {
                Stop-Install 'Claude Code' 'Claude Code was installed, but this window cannot find it. Close this window, press Win+R and paste the line from Aaron''s email again.' -again -command 'Get-Command claude'
                return
            }
            Write-Step 'Claude Code' 'done'
        }

        # The assistant's files. Git fails where it would ask for a password, which no one would see.
        Write-Host "Getting the assistant's files. This can take some minutes."
        $prompt = $env:GIT_TERMINAL_PROMPT
        try {
            $env:GIT_TERMINAL_PROMPT = '0'
            if (-not (Update-Files)) { return }
        } finally { $env:GIT_TERMINAL_PROMPT = $prompt }
        Write-Step $filesStep 'done'

        # The installer prints a line per step and, once it has run its steps, its own last line, which
        # starts "The install is done." or "The install stopped:". Its lines show as they come, and a
        # stop line is remembered, since Python can still write to standard error after it. A failure
        # before that line (a traceback, a failed import, an error caught before any step) also exits
        # non-zero, so the code alone cannot tell; the stop line can.
        # Its error output (a traceback) shows and is kept with the rest. The last 40 lines go to the
        # handoff, and each step line (`<step>: done`, `<step>: failed: <problem>`, `<step>: not
        # finished, the install went on: <problem>`) to its steps.
        # Exit code 3 with the line "The install is done." means that it finished but a step failed. The
        # line names those steps; a sign-in still to make has the same step line and is no failure.
        $stopLine = $null
        $doneLine = $null
        $wentOn = @()
        $tail = @()
        $failed = $null
        $installer = @('run', '-q', '--no-project', '--python', '3.13', '--directory', (Join-Path $app 'src'), 'python', '-m', 'stevens_setup', 'install-all', '--client-id', $clientId, '--tenant', $tenant, '--address', $address)
        # An earlier run's file would be read as this one's where Python fails before it can clear it.
        Remove-Item -LiteralPath $failure -Force -ErrorAction SilentlyContinue
        $record.Installer = $true
        Write-Host 'Setting up the assistant. This can take some minutes. Keep this window open.'
        Invoke-Program 'uv' $installer | ForEach-Object {
            $line = $_
            Write-Host $line
            if ($line.StartsWith('The install stopped:')) { $stopLine = $line }
            if ($line.StartsWith('The install is done.')) { $doneLine = $line }
            $tail = @($tail) + $line
            if ($tail.Count -gt 40) { $tail = $tail[-40..-1] }
            if ($line -match '^(.{1,80}?): (done|skipped|failed|not finished, the install went on)(: (.*))?$') {
                $name, $state, $problem = $Matches[1], $Matches[2], $Matches[4]
                if ($state -eq 'failed') { $failed = @($name, $problem) }
                if ($state -like 'not finished*') { $wentOn += , @($name, $problem) }
                $record.Steps += if ($state -like 'not finished*') { $line } else { "${name}: $state" }
            }
        }
        $code = $LASTEXITCODE
        if ($code -eq 3 -and $doneLine -and -not $stopLine) {
            $named = if ($doneLine -match 'These steps failed: (.*?)\. (Still to do|The report)') { ", $($Matches[1])," }
            $steps = @($wentOn | Where-Object { $named -and $named.Contains(", $($_[0]),") })
            if (-not $steps) { $steps = $wentOn }
            $record.WentOn = @(foreach ($one in $steps) { "$($one[0]): $($one[1])" })
            if (-not $record.WentOn) { $record.WentOn = @($doneLine) }
            Write-Handoff '' 'the installer' $doneLine (Format-Command (@('uv') + $installer)) $tail 'The last 40 lines the installer printed:'
        } elseif ($code -ne 0 -or $stopLine) {
            $lead = if ($stopLine) { '' }
                elseif ($record.Cause) { 'The install stopped: uv could not be started.' }
                else { "The install stopped: the installer ended without finishing (exit code $code)." }
            $where = if ($failed) { $failed }
                elseif ($stopLine) { @('the installer', $stopLine) }
                elseif ($record.Cause) { @('the installer', $record.Cause) }
                else { @('the installer', "it ended without finishing (exit code $code).") }
            Write-Handoff $lead $where[0] $where[1] (Format-Command (@('uv') + $installer)) $tail 'The last 40 lines the installer printed:'
        }
    } finally {
        if ($lock) { $lock.Dispose() }
    }
}
