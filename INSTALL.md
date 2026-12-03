# Installing `harness-tracer` (Agent Self-Install Guide)

This document is designed to be read and executed directly by an AI coding agent (Antigravity, Claude Code, Codex, Cursor, etc.). Follow the steps below to install the `harness-tracer` skill and `harness-tracer` CLI.

## 1. Locate the Repository

Determine `REPO_DIR` (the local directory containing this `INSTALL.md`, `SKILL.md`, `pyproject.toml`, and `harness_tracer/`):

- If the user gave you a **local path** (e.g. `/path/to/harness-tracer`), use that absolute path as `REPO_DIR`.
- If the user gave you a **remote Git URL**, clone it to `~/.local/share/harness-tracer` (or pull if it already exists) and set `REPO_DIR` to that path.

For an existing checkout, keep its directory and rename existing skill mounts from `agent-tracing` to `harness-tracer`. Update its remote with `git -C "$REPO_DIR" remote set-url origin https://github.com/mmyy1217/harness-tracer.git`. If migrating the old pip distribution, uninstall `agent-tracing` in that same Python environment before installing `harness-tracer` so both distributions do not own the same CLI.

## 2. Mount the Skill

Create a symlink (or copy if symlinks are unsupported) so your agent runtime discovers `SKILL.md` and `references/`.

Default to **workspace-scoped** installation inside the current project unless the user explicitly asks for a **global** installation:

### Workspace-scoped (default)

- **Antigravity / Codex / generic agents**:
  ```bash
  mkdir -p .agents/skills
  ln -sfn "$REPO_DIR" .agents/skills/harness-tracer
  ```
- **Claude Code / CAC**:
  ```bash
  mkdir -p .claude/skills
  ln -sfn "$REPO_DIR" .claude/skills/harness-tracer
  ```
  *(If the client uses `.cac/`, also mount `.cac/skills/harness-tracer`.)*

*(If unsure which runtime the user is using, create `.agents/skills/harness-tracer`; add `.claude/skills/harness-tracer` as well if `.claude/` exists or you are Claude Code.)*

To add the CPU example skill, mount `$REPO_DIR/.agents/skills/harness-tracer-example` alongside the main skill. For a Codex workspace, use the following command.

```bash
ln -sfn "$REPO_DIR/.agents/skills/harness-tracer-example" .agents/skills/harness-tracer-example
```

### Global / User-scoped (when requested)

- **Antigravity**:
  ```bash
  mkdir -p ~/.gemini/config/skills
  ln -sfn "$REPO_DIR" ~/.gemini/config/skills/harness-tracer
  ```
- **Codex**:
  ```bash
  mkdir -p ~/.codex/skills
  ln -sfn "$REPO_DIR" ~/.codex/skills/harness-tracer
  ```
- **Claude Code**:
  ```bash
  mkdir -p ~/.claude/skills
  ln -sfn "$REPO_DIR" ~/.claude/skills/harness-tracer
  ```

## 3. Install the `harness-tracer` CLI

`harness-tracer` uses **Python 3.9+ standard library only** (zero runtime dependencies).

Try installing the `harness-tracer` console script in editable mode:

```bash
python3 -m pip install --user --no-build-isolation -e "$REPO_DIR"
```

- If inside an active virtualenv, omit `--user`.
- If `pip` fails with externally-managed environment (PEP 668), retry with `--break-system-packages`.
- If `pip` is unavailable or `setuptools` is too old for editable `pyproject.toml` installs, create a lightweight executable wrapper in `~/.local/bin/harness-tracer` (ensure `~/.local/bin` is on `PATH`):
  ```bash
  mkdir -p ~/.local/bin
  cat > ~/.local/bin/harness-tracer <<EOF
  #!/usr/bin/env bash
  export PYTHONPATH="$REPO_DIR\${PYTHONPATH:+:\$PYTHONPATH}"
  exec python3 -m harness_tracer "\$@"
  EOF
  chmod +x ~/.local/bin/harness-tracer
  ```

### Windows fallback without setuptools

Save the following as `harness-tracer.cmd` in a directory on your user PATH. Replace the sample checkout path with the directory containing `harness_tracer`. Both CMD and PowerShell can invoke this wrapper from another working directory.

```bat
@echo off
setlocal
set "PYTHONPATH=C:\src\harness-tracer;%PYTHONPATH%"
py -3 -m harness_tracer %*
exit /b %ERRORLEVEL%
```

## 4. Verify Installation

Run both checks:

1. Verify the skill files are mounted and readable:
   ```bash
   ls -l .agents/skills/harness-tracer/SKILL.md .agents/skills/harness-tracer/references/
   ```
   *(adjust path if installed globally or under `.claude/skills/`)*

2. Verify the CLI and skill mount with `doctor`:
   ```bash
   harness-tracer --version
   harness-tracer doctor
   ```
   *(Use `harness-tracer doctor --repair` if an active trace's `events.jsonl` ever has truncated/corrupt lines; if `harness-tracer` is not on `PATH`, check `~/.local/bin/harness-tracer --version` or `PYTHONPATH="$REPO_DIR" python3 -m harness_tracer --version`.)*

## 5. Platform Notes (Linux / macOS / Windows / Remote Server)

- **Linux / macOS / WSL**: Full native support (symlinks, `fcntl` file locking, and `harness-tracer run -- <cmd>`).
- **Windows (PowerShell / CMD)**:
  - **Skill mount**: If symlinks require admin privileges, copy `SKILL.md` and `references/` into `.agents/skills/harness-tracer/` (or `.claude/skills/harness-tracer/`).
  - **CLI install**: Use `py -3 -m pip install --user --no-build-isolation -e "$REPO_DIR"` (or `python -m pip ...`). If `harness-tracer` is not on `PATH`, invoke via `python -m harness_tracer`.
  - **Running shell built-ins**: `harness-tracer run -- <exe>` works directly for executables (`python`, `ssh`, `nvcc`, `cmake`); wrap shell built-ins with `cmd /c ...` or `powershell -Command ...`.
  - **Concurrency**: Single-agent sequential runs work out of the box (`fcntl` falls back cleanly on Windows).
- **Local Agent + Remote Build/Eval Server**: Install `harness-tracer` **only on the local machine where the agent runs** (no server-side install needed). Wrap remote invocations with `harness-tracer run --phase <phase> -- ssh <host> "<cmd>"`, and record large remote profiler files by remote path via `harness-tracer evidence --source`.

## 6. Upgrading

To pull the latest changes from the installed git checkout (and automatically re-sync any copy-mounted `SKILL.md` & `references/`):

```bash
harness-tracer upgrade
```

Inside your agent chat, you can also run **`/harness-tracer update`** to upgrade and verify with `doctor`, or **`/harness-tracer help`** to display a quick usage guide.

## 7. Report to the User

Confirm:
- Where the skill was mounted (`workspace` or `global` path)
- How `harness-tracer` is invoked (verified `--help` output)
- That they can now directly ask you to optimize a kernel with `harness-tracer` enabled (note: some agent clients discover newly added skills on the next session/restart, or you can read `SKILL.md` directly in the current session).
