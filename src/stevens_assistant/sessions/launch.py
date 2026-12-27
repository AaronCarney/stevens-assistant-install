"""The launch of each kind of session: its command line, its environment and the files they name
(Stevens project, `docs/design/sessions.md`, "The limits, against assistant CH-17"). Nothing in the
working folder sets a limit.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from importlib.resources import files
from pathlib import Path

SECRET = "STEVENS_ASSISTANT_SECRET"
"""The variable that holds the parts' secret. The relay and the hooks read it and the three below."""
SESSION = "STEVENS_ASSISTANT_SESSION"
RELAY_ENDPOINT = "STEVENS_ASSISTANT_RELAY_ENDPOINT"
HOOKS_ENDPOINT = "STEVENS_ASSISTANT_HOOKS_ENDPOINT"

"""The folder in the core's folder that the core's sessions run Claude Code from, its sign-in held there
(`docs/design/sessions.md`, "What Claude Code and git take from around a session")."""

HOOK_TIMEOUT = 30
"""In seconds: how long Claude Code waits for the waiting session's hook, which gives up sooner by itself."""

TOOL_HOOK_TIMEOUT = 10
"""In seconds: how long Claude Code waits for the hook that shows code's text after a tool call, which
gives up sooner by itself."""

_SERVER = "assistant"
"""The MCP server's name, which settings.json's allow rule names too."""

_STEERING = ("CLAUDE", "ANTHROPIC", "GIT_")
"""How the names begin of the variables that change what Claude Code or git does."""

_GIT = {"safe.bareRepository": "explicit", "core.fsmonitor": "false"}
"""Claude Code runs git in the working folder. These keep git from running a command that files planted
there name, should CH-112's rules on what is written there miss one."""


@dataclass(frozen=True)
class Endpoints:
    """The names of the core's two pipe endpoints."""

    relay: str
    hooks: str


@dataclass(frozen=True)
class Launch:
    argv: tuple[str, ...]
    env: Mapping[str, str] = field(repr=False)
    """The whole environment, the parts' secret included."""
    folder: Path


@dataclass(frozen=True)
class _Files:
    interactive: Path
    background: Path
    mcp: Path
    instructions: Path


@dataclass(frozen=True)
class Launches:
    """Made by `write` at each start of the core."""

    _claude: Path
    _files: _Files
    _work_folder: Path
    _waiting_model: str
    _background_model: str
    _env: Mapping[str, str] = field(repr=False)

    @classmethod
    def write(
        cls,
        *,
        claude: Path,
        python: Path,
        core_folder: Path,
        work_folder: Path,
        endpoints: Endpoints,
        secret: str,
        inherited: Mapping[str, str],
        waiting_model: str,
        background_model: str,
    ) -> Launches:
        """Writes the files every launch names into the core's folder. `inherited` is the core's own
        environment. `waiting_model` and `background_model` are the models the waiting and the
        background sessions run, as `claude --model` takes them. Raises `ValueError` where one of
        the two folders lies inside the other, because a session could then write its own limits."""
        core, work = core_folder.resolve(), work_folder.resolve()
        if core.is_relative_to(work) or work.is_relative_to(core):
            raise ValueError(f"the core's folder and the working folder lie inside each other: {core}")
        env = {
            **{k: v for k, v in inherited.items() if not k.upper().startswith(_STEERING)},
            **_git_environment(work),
            "ENABLE_CLAUDEAI_MCP_SERVERS": "false",
            "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
            "CLAUDE_CODE_DISABLE_CLAUDE_MDS": "1",
            # A long tool call stays in front: in the background, its report would reach the waiting
            # session's hook as if he had typed it.
            "CLAUDE_CODE_MCP_AUTO_BACKGROUND_MS": "0",
            SECRET: secret,
            RELAY_ENDPOINT: endpoints.relay,
            HOOKS_ENDPOINT: endpoints.hooks,
        }
        files = _write_files(core / "sessions", python)
        return cls(claude, files, work, waiting_model, background_model, env)

    def waiting(self, session: str) -> Launch:
        """In the dashboard's panel, where ConPTY needs the whole screen redrawn. It writes no
        hyperlink, because xterm.js draws one as its text alone and so hides a Markdown link's
        address, which dashboard R-224 keeps in view; Claude Code then prints the address."""
        panel = {"CLAUDE_CODE_ALT_SCREEN_FULL_REPAINT": "1", "FORCE_HYPERLINK": "0"}
        options = ("--model", self._waiting_model, "--tools", "")
        return self._launch(session, self._files.interactive, options, panel)

    def background(self, session: str, *, max_turns: int, schema: str | None = None) -> Launch:
        """Its task prompt goes in on standard input. Given a JSON schema, Claude Code checks the
        session's answer against it (`--json-schema`), as for a judgement run. A job given a schema
        is a drafting job (`RequestJob.schema`, E4.3b outcome 7), which reads others' text and
        needs no tool, so it is launched as a judgement run is: no tool, no instructions and no way
        to the core (reviewer's review of lane-e/e4.3b, medium 4)."""
        printed = ("-p", "--output-format", "stream-json", "--verbose")
        model = ("--model", self._background_model)
        options = (*printed, "--max-turns", str(max_turns), *model)
        if schema is not None:
            return self._without_tools(session, (*options, "--tools", "", "--json-schema", schema))
        return self._launch(session, self._files.background, (*options, "--tools", "Agent"))

    def judgement(self, session: str, *, model: str, schema: str | None = None) -> Launch:
        """One question to a model, given on standard input. It has no tool, so it gets neither the
        instructions, which describe the tools, nor what a part needs to reach the core. Given a
        JSON schema, Claude Code checks the answer against it (`--json-schema`). It prints
        `stream-json`, as `background` does, because a hold and the plan's limit appear in no other
        output (`usage.U4`, `usage.U5`)."""
        printed = ("-p", "--output-format", "stream-json", "--verbose")
        shaped = () if schema is None else ("--json-schema", schema)
        return self._without_tools(session, (*printed, "--model", model, "--tools", "", *shaped))

    def _without_tools(self, session: str, options: tuple[str, ...]) -> Launch:
        """A print run with no MCP configuration, no instructions and none of what a part needs to
        reach the core."""
        argv = self._limited(session, self._files.background, options)
        of_the_parts = {SECRET, RELAY_ENDPOINT, HOOKS_ENDPOINT}
        env = {name: value for name, value in self._env.items() if name not in of_the_parts}
        return Launch(argv, env, self._work_folder)

    def _launch(
        self,
        session: str,
        settings: Path,
        options: tuple[str, ...],
        extra_env: Mapping[str, str] | None = None,
    ) -> Launch:
        argv = (
            *self._limited(session, settings, options),
            *("--mcp-config", str(self._files.mcp)),
            *("--append-system-prompt-file", str(self._files.instructions)),
        )
        return Launch(argv, {**self._env, **(extra_env or {}), SESSION: session}, self._work_folder)

    def _limited(self, session: str, settings: Path, options: tuple[str, ...]) -> tuple[str, ...]:
        """What every command line holds. Without `--mcp-config` it has no MCP server at all."""
        return (
            str(self._claude),
            *options,
            "--restricted",
            *("--permission-mode", "dontAsk"),
            *("--settings", str(settings)),
            # His own user settings are left out, so the product's sessions and his own Claude Code
            # each run on their own settings; the sign-in of Claude Code's default folder is shared.
            *("--setting-sources", "project,local"),
            "--strict-mcp-config",
            *("--session-id", session),
        )


def _git_environment(work_folder: Path) -> dict[str, str]:
    env = {
        "GIT_CONFIG_COUNT": str(len(_GIT)),
        # Git looks for a repository in the working folder and not in the folders above it.
        "GIT_CEILING_DIRECTORIES": str(work_folder.parent),
    }
    for number, (key, value) in enumerate(_GIT.items()):
        env |= {f"GIT_CONFIG_KEY_{number}": key, f"GIT_CONFIG_VALUE_{number}": value}
    return env


def _write_files(folder: Path, python: Path) -> _Files:
    folder.mkdir(parents=True, exist_ok=True)
    limits = json.loads(_template("settings.json"))
    # A background session gets no prompt he typed, so it has no hook that would take one as his.
    chats_hook = {
        "type": "command",
        **_module(python, "stevens_assistant.relay.hook"),
        "timeout": HOOK_TIMEOUT,
        "onFailure": "block",
    }
    # With no onFailure, a failure shows nothing and blocks nothing: the dashboard still shows the
    # prompt (`docs/areas/dashboard/design/dashboard-edge.md`, "When a step fails").
    tool_hook = {
        "type": "command",
        **_module(python, "stevens_assistant.relay.tool_hook"),
        "timeout": TOOL_HOOK_TIMEOUT,
    }
    hooks = {
        "UserPromptSubmit": [{"hooks": [chats_hook]}],
        "PostToolUse": [{"matcher": f"mcp__{_SERVER}__.*", "hooks": [tool_hook]}],
    }
    relay = {"type": "stdio", **_module(python, "stevens_assistant.relay")}
    written = _Files(
        interactive=folder / "interactive.json",
        background=folder / "background.json",
        mcp=folder / "mcp.json",
        instructions=folder / "instructions.md",
    )
    # Tap mode, so that the listen control's one voice key starts dictation with no key-repeat
    # (`docs/areas/dashboard/design/voice.md`; `docs/reference/claude-code/terminal.json`, K3).
    voice = {"enabled": True, "mode": "tap"}
    _write(written.interactive, json.dumps({**limits, "hooks": hooks, "voice": voice}, indent=2))
    _write(written.background, json.dumps(limits, indent=2))
    _write(written.mcp, json.dumps({"mcpServers": {_SERVER: relay}}, indent=2))
    _write(written.instructions, _template("instructions.md"))
    return written


def _module(python: Path, name: str) -> dict[str, object]:
    # Python starts in the working folder, and without -I would load a module planted there.
    return {"command": str(python), "args": ["-I", "-m", name]}


def _template(name: str) -> str:
    return files(__package__).joinpath(name).read_text(encoding="utf-8")


def _write(file: Path, text: str) -> None:
    file.write_text(text, encoding="utf-8")
