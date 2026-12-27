# Remote help

Sections 2 to 5 start the assistant's first run, update it and remove it, after Stevens's own install (`INSTALL.md`). They are for Stevens's own Claude Code (a session he opens himself), which Aaron drives over Remote Control from his Claude app. Follow each step in order and do nothing outside them; where a result is not the one shown, stop and tell Aaron. The sections and steps keep the numbers they had in `INSTALL.md`.

Follow only these steps, and change no file in the clone.

## Rules for sections 2 to 5

- Aaron starts this session in a folder outside the clone, and has it print this file with `Get-Content` rather than open it.
- Run each code block in Windows PowerShell 5.1, by passing it whole to `powershell.exe` from the shell tool (Git Bash):

  ```bash
  powershell.exe -NoProfile -ExecutionPolicy Bypass -Command - <<'PS'
  <the block's lines>
  PS
  ```

  The quotes around the first `PS` keep Git Bash from changing `$` names. `-ExecutionPolicy Bypass` applies to that one process and changes no setting. Without it, under Windows' default policy a block cannot load a module such as PowerShellGet. Do not run a block in Git Bash itself or in PowerShell 7.
- A statement that spans lines in a block, such as an `if` with its braces, a here-string, or a line ending in a backtick or a pipe, is followed by a blank line. PowerShell reading a block this way runs such a statement only once a blank line follows it, and otherwise drops it and every line after it, with exit code 0 and no error. An `else`, `elseif`, `catch` or `finally` goes on the line after the closing brace with no blank line between, since a blank line there would end the statement before it.
- Every step that reads or changes this laptop or an account needs Aaron's go at that time. A go for one step covers that step only.
- An update can take more than ten minutes. Run them in the background and wait for them to end.
- Keep the full output of each command (section 5).
## 2. First run

The first run stores the assistant's first settings, takes in what his account holds, and tells him once what else he can turn on. It writes to his account, so once it has ended well it is not run again.

4. **Only when Aaron says to run it.** That is after the product has read one message's headers (the first step of first use).

    ```powershell
    Set-Location "$env:LOCALAPPDATA\StevensAssistant\app"
    uv run --no-project --python 3.13 --directory src python -m stevens_setup first-run
    "exit code $LASTEXITCODE"
    ```

    Good: `the first run's mark`, `wait for the core to exit` and `start` read `done`, exit code 0. Then check that the core ran it and that it ended well:

    ```powershell
    Start-Sleep -Seconds 30
    Test-Path "$env:LOCALAPPDATA\StevensAssistant\core\setup\set-up-ended.json"
    Select-String -Path "$env:LOCALAPPDATA\StevensAssistant\core\logs\core.log" -Pattern 'first run|set_up_product|set-up-ended|setup' | Select-Object -Last 20
    ```

    Good: `True`, and a line `the first run is asked for; starting set_up_product`. If the log says `set_up_product is not built`, the first run has not happened: stop and tell Aaron. If the file is still missing after the wait, setup failed, and it runs again at the next logon; `core.log` says why. Give Aaron the lines.

    If a step failed, tell Aaron, and run `first-run` again only on his word. If it refuses because `set-up-ended.json` is there, the first run has ended well. Never delete that file or `first-run.json`; a second run after a good one is Aaron's decision. If it refuses because the task is missing or disabled, tell Aaron: the install has not finished.

## 3. Update

An update stops the core, pulls the product's `main` from GitHub, and installs it by the same steps as the install.

5. **Update** (waits on Aaron's go). First run it with `--dry-run` added, which reads `would run` for each step and changes nothing; then without it:

    ```powershell
    Set-Location "$env:LOCALAPPDATA\StevensAssistant\app"
    uv run --no-project --python 3.13 --directory src python -m stevens_setup update
    "exit code $LASTEXITCODE"
    ```

    Good: `stop the core` reads `done` or `skipped` and `pull` reads `done`, then `install, as a new process:` and the install's report, each step reading `done` or `skipped`, exit code 0. Then check that the new commit is the one installed:

    ```powershell
    git -C "$env:LOCALAPPDATA\StevensAssistant\app" remote get-url origin
    git -C "$env:LOCALAPPDATA\StevensAssistant\app" rev-parse HEAD
    Get-Content "$env:LOCALAPPDATA\StevensAssistant\core\setup\installed.json"
    Test-Path "$env:LOCALAPPDATA\StevensAssistant\core\setup\update.json"
    ```

    Good: the first line is the GitHub address `https://github.com/AaronCarney/stevens-assistant-install.git` (any other address is a fault: tell Aaron), the commit in `installed.json` is the one `rev-parse` prints, and `False`: the install's last step started the core, and its first start ran the update and removed `update.json`. If it is `True`, wait 30 seconds and run the last line again. Then read what the core said about the update:

    ```powershell
    Select-String -Path "$env:LOCALAPPDATA\StevensAssistant\core\logs\core.log" -Pattern "settings' update step|an update is marked" | Select-Object -Last 3
    ```

    Good: the last line reads `settings' update step ran; ... removed`, with a time after the update. Any other last line, such as `an update is marked, but settings' update step is not built; mark kept` or one saying the step failed and the file is kept, means his defaults have not moved to the update's: give Aaron the lines.

    If it stops before the install (uncommitted changes, a pull that is not a fast-forward, or a failed sign-in to GitHub), the logon task is left disabled. Tell Aaron, and change nothing in the folder. On his go, run the install command, which enables the task again: in `$env:LOCALAPPDATA\StevensAssistant\app`, `uv run --no-project --python 3.13 --directory src python -m stevens_setup install --client-id "CLIENT_ID" --tenant "TENANT_ID" --address "ADDRESS"`, with the three values from `$env:LOCALAPPDATA\StevensAssistant\core\core.toml`. If an install step fails, tell Aaron; once the cause is fixed, and on his go, run `update` again.

## 4. Remove

6. **Remove the product.** Only on Aaron's word.

    ```powershell
    Set-Location "$env:LOCALAPPDATA\StevensAssistant\app"
    uv run --no-project --python 3.13 --directory src python -m stevens_setup remove
    "exit code $LASTEXITCODE"
    ```

    Good: the three `remove ...` steps read `done` or `skipped`, exit code 0. This removes the logon task, both shortcuts and the `stevens-assistant:` link type. It leaves the three folders under `$env:LOCALAPPDATA\StevensAssistant` (with the records and settings), the two PowerShell modules, and the sign-ins in Windows. Delete none of them.

## 5. The log

7. Each command except a dry run adds its report, with the time, to `setup.log`. Show it with:

    ```powershell
    Get-Content "$env:LOCALAPPDATA\StevensAssistant\core\setup\setup.log"
    ```

    Good: an entry for each command run. A message printed before any step (such as `install: ...`) is only on screen, so keep the screen output too.
