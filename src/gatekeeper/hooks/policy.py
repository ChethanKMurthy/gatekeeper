"""PreToolUse policy: what the review agent may run and write.

Rules:

* Bash commands must not reach the network: network clients (curl, wget,
  ssh, nc, ...), package installs (pip, npm, uv add, ...), remote git
  operations (push, fetch, clone, ...), ``/dev/tcp`` redirections, inline
  interpreter code that imports network modules, and decoded payloads piped
  into a shell are all denied.
* Bash commands must not write outside the sandbox workspace
  (``.gatekeeper/work/``): redirections, ``tee``, ``cp``/``mv``/``rm`` and
  friends, in-place edits, and git commands that change the repository are
  checked against the workspace after resolving ``..`` and symlinks.
* Write, Edit, MultiEdit and NotebookEdit may only touch files inside the
  workspace.

Every compound command is split on ``;``, ``&&``, ``||``, ``|``, ``&`` and
newlines, and command substitutions and ``sh -c`` strings are checked
recursively, so chaining cannot smuggle a command past the policy. Anything
the policy cannot parse is denied.
"""

from __future__ import annotations

import base64
import binascii
import os
import re
import shlex
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

WORKSPACE = Path(".gatekeeper") / "work"
MAX_DEPTH = 4

NETWORK_COMMANDS = frozenset(
    {"curl", "wget", "nc", "ncat", "netcat", "ssh", "scp", "sftp", "rsync", "ftp", "tftp", "telnet",
     "socat", "ping", "dig", "nslookup", "host", "aria2c", "http", "https", "xh", "lynx", "w3m",
     "links", "openssl", "nmap", "mosh", "svn", "hg", "fetch", "invoke-webrequest", "iwr"}
)  # fmt: skip
INSTALLERS = frozenset(
    {"pip", "pip3", "pipx", "uvx", "npx", "bunx", "conda", "mamba", "apt", "apt-get", "yum", "dnf",
     "apk", "brew", "gem", "easy_install", "port", "choco", "winget", "snap"}
)  # fmt: skip
INSTALL_SUBCOMMANDS = {
    "npm": {"install", "i", "ci", "add", "update", "exec", "publish", "login"},
    "yarn": {"add", "install", "dlx", "up", "upgrade", "publish"},
    "pnpm": {"add", "install", "i", "dlx", "update", "publish"},
    "bun": {"add", "install", "i", "x", "update"},
    "uv": {"add", "sync", "lock", "tool", "pip", "publish", "self"},
    "poetry": {"add", "install", "update", "lock", "publish", "self"},
    "cargo": {"install", "add", "fetch", "update", "publish"},
    "go": {"get", "install", "mod"},
    "docker": {"pull", "push", "run", "login", "build", "exec", "compose"},
    "podman": {"pull", "push", "run", "login", "build", "exec"},
}
GIT_NETWORK = frozenset({"push", "pull", "fetch", "clone", "ls-remote", "submodule", "remote", "send-email",
                         "request-pull", "archive"})  # fmt: skip
GIT_READ_ONLY = frozenset(
    {"status", "diff", "log", "show", "rev-parse", "merge-base", "ls-files", "ls-tree", "blame",
     "cat-file", "describe", "shortlog", "grep", "name-rev", "rev-list", "for-each-ref", "show-ref",
     "version", "help", "--version", "apply"}  # apply is checked separately (only --check / --stat)
)  # fmt: skip
WRAPPERS = frozenset({"sudo", "doas", "nohup", "time", "nice", "ionice", "stdbuf", "command", "exec",
                      "builtin", "unbuffer", "caffeinate", "chronic"})  # fmt: skip
SHELLS = frozenset({"sh", "bash", "zsh", "dash", "ksh", "fish", "busybox"})
INTERPRETERS = {"python": "-c", "python3": "-c", "perl": "-e", "ruby": "-e", "node": "-e", "deno": "eval",
                "php": "-r", "osascript": "-e", "pwsh": "-c", "powershell": "-c"}  # fmt: skip
NETWORK_CODE = re.compile(
    r"\b(socket|urllib|urllib3|requests|httpx|aiohttp|http\.client|ftplib|smtplib|telnetlib|paramiko|"
    r"websocket|fetch\s*\(|XMLHttpRequest|net\.connect|https?\.request|require\(\s*['\"](?:node:)?(?:https?|net|dgram|tls|http2)['\"]\s*\)|"
    r"child_process|LWP|IO::Socket|"
    r"Net::HTTP|open-uri|curl_exec|Invoke-WebRequest|pip\b.*install)"
)  # fmt: skip
WRITE_CODE = re.compile(
    r"open\([^)]*['\"][wax+]b?['\"]|write_text|write_bytes|os\.remove|os\.unlink|os\.rename|os\.replace|"
    r"shutil\.(?:rmtree|move|copy\w*)|os\.makedirs|os\.mkdir|\.unlink\(|rmdir|File\.write|fs\.write|"
    r"writeFile|Set-Content|Out-File"
)  # fmt: skip
WRITE_COMMANDS = frozenset({"cp", "mv", "rm", "rmdir", "mkdir", "touch", "ln", "chmod", "chown", "chgrp",
                            "install", "truncate", "shred", "unlink", "mktemp", "rsync", "tar", "unzip",
                            "patch", "split", "csplit"})  # fmt: skip
DECODERS = re.compile(r"\bbase64\b[^|;&]*(?:-d|--decode|-D)\b|\bxxd\b[^|;&]*-r|\bopenssl\b[^|;&]*\bbase64\b|"
                      r"\bbase32\b[^|;&]*(?:-d|--decode)|\brev(?![\w-])|\bprintf\b[^|;&]*\\x")  # fmt: skip
SAFE_DEVICES = frozenset({"/dev/null", "/dev/stdout", "/dev/stderr", "/dev/tty"})
_SUBST = re.compile(r"\$\(([^()]*(?:\([^()]*\)[^()]*)*)\)|`([^`]*)`|[<>]\(([^()]*)\)")
_ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_B64 = re.compile(r"^[A-Za-z0-9+/]{16,}={0,2}$")
_OPERATORS = frozenset({";", "&&", "||", "|", "&", "|&", ";;", "\n", "(", ")"})
_REDIRECTS = frozenset({">", ">>", ">|", "&>", "&>>", ">&", "<>"})


@dataclass(frozen=True, slots=True)
class Decision:
    behavior: Literal["allow", "deny"]
    reason: str = ""
    rule: str = ""

    @property
    def allowed(self) -> bool:
        return self.behavior == "allow"


ALLOW = Decision("allow")


def _deny(rule: str, reason: str) -> Decision:
    return Decision("deny", reason, rule)


class _Policy:
    def __init__(self, root: Path) -> None:
        self.root = root.resolve()
        self.workspace = (self.root / WORKSPACE).resolve()

    # -- paths -----------------------------------------------------------------

    def inside_workspace(self, raw: str, cwd: Path) -> bool:
        if raw in SAFE_DEVICES:
            return True
        if "$" in raw or "*" in raw or "?" in raw or (raw.startswith("~") and not raw.startswith("~/")):
            return False  # cannot know where it points
        path = Path(os.path.expanduser(raw))
        if not path.is_absolute():
            path = cwd / path
        resolved = Path(os.path.realpath(path))  # follows symlinks, collapses ..
        return resolved == self.workspace or self.workspace in resolved.parents

    # -- bash ------------------------------------------------------------------

    def bash(self, command: str, depth: int = 0) -> Decision:
        if depth > MAX_DEPTH:
            return _deny("too_deep", "command nests shells or substitutions too deeply to check")
        if "/dev/tcp/" in command or "/dev/udp/" in command:
            return _deny("network", "command opens a network connection through /dev/tcp")
        for m in _SUBST.finditer(command):
            inner = next(g for g in m.groups() if g is not None)
            d = self.bash(inner, depth + 1)
            if not d.allowed:
                return d
        flattened = _SUBST.sub(" SUBST ", command)
        if re.search(
            r"\|\s*(?:sudo\s+)?(?:sh|bash|zsh|dash|python3?|perl|ruby|node|eval|source)\b", flattened
        ) and DECODERS.search(flattened):
            return _deny("obfuscated", "command decodes a payload and pipes it into an interpreter")
        try:
            # Newlines separate commands just like ';' (quoted newlines only gain a harmless ' ; ').
            lexer = shlex.shlex(flattened.replace("\n", " ; "), posix=True, punctuation_chars=";&|<>()")
            lexer.whitespace_split = True
            lexer.commenters = ""
            tokens = list(lexer)
        except ValueError:
            return _deny("unparseable", "command could not be parsed (unbalanced quotes)")
        cwd = self.root
        for segment in _segments(tokens):
            if not segment:
                continue
            d, cwd = self.segment(segment, cwd, depth)
            if not d.allowed:
                return d
        return ALLOW

    def segment(self, words: list[str], cwd: Path, depth: int) -> tuple[Decision, Path]:
        words, redirects = _split_redirects(words)
        for target in redirects:
            if not self.inside_workspace(target, cwd):
                return _deny("write_outside", f"redirects output to '{target}', outside {WORKSPACE}/"), cwd
        for word in words:
            if _B64.match(word):
                decoded = _decode(word)
                if decoded is not None:
                    d = self.bash(decoded, depth + 1)
                    if not d.allowed:
                        return _deny("obfuscated", f"base64 payload decodes to a denied command ({d.rule})"), cwd
        words = _strip_wrappers(words)
        if not words:
            return ALLOW, cwd
        name = os.path.basename(words[0]).lower()
        args = words[1:]
        if name == "cd":
            target = args[0] if args else str(Path.home())
            new = Path(os.path.expanduser(target))
            return ALLOW, (new if new.is_absolute() else cwd / new)
        if name in NETWORK_COMMANDS:
            return _deny("network", f"'{name}' reaches the network"), cwd
        if name in INSTALLERS:
            return _deny("network", f"'{name}' installs or downloads packages"), cwd
        sub = next((a for a in args if not a.startswith("-")), "")
        if name in INSTALL_SUBCOMMANDS and sub in INSTALL_SUBCOMMANDS[name]:
            return _deny("network", f"'{name} {sub}' downloads or publishes packages"), cwd
        if name in ("python", "python3") and "-m" in args:
            module = args[args.index("-m") + 1] if args.index("-m") + 1 < len(args) else ""
            if module in ("pip", "ensurepip", "http.server", "smtpd", "ftplib", "venv"):
                return _deny("network", f"'python -m {module}' is not allowed"), cwd
        if name == "gh":
            return self.gh(args), cwd
        if name == "git":
            return self.git(args, cwd), cwd
        if name in SHELLS:
            if "-c" in args and args.index("-c") + 1 < len(args):
                return self.bash(args[args.index("-c") + 1], depth + 1), cwd
            if any(not a.startswith("-") for a in args):
                return _deny("opaque_script", f"'{name}' runs a script file the policy cannot inspect"), cwd
            return ALLOW, cwd
        if name in ("eval", "source", "."):
            return self.bash(" ".join(args), depth + 1), cwd
        if name in INTERPRETERS:
            flag = INTERPRETERS[name]
            if flag in args and args.index(flag) + 1 < len(args):
                code = args[args.index(flag) + 1]
                if NETWORK_CODE.search(code):
                    return _deny("network", f"inline {name} code uses a network API"), cwd
                if WRITE_CODE.search(code):
                    return _deny("write_outside", f"inline {name} code writes files; use the workspace tools"), cwd
            return ALLOW, cwd
        if name == "xargs":
            rest = [a for a in args if not a.startswith("-")]
            return (self.segment(rest, cwd, depth + 1)[0] if rest else ALLOW), cwd
        if name == "find" and any(a in ("-delete", "-exec", "-execdir", "-ok", "-fprint", "-fls") for a in args):
            return _deny("write_outside", "'find' with -delete or -exec can modify files"), cwd
        if name == "sed" and any(a == "-i" or a.startswith("-i") or a == "--in-place" for a in args):
            return self.targets(name, [a for a in args[1:] if not a.startswith("-")][1:] or args[-1:], cwd), cwd
        if name in ("perl", "ruby") and any(a.startswith(("-i", "-pi")) for a in args):
            return _deny("write_outside", f"'{name} -i' edits files in place"), cwd
        if name == "tee":
            return self.targets(name, [a for a in args if not a.startswith("-")], cwd), cwd
        if name == "dd":
            outs = [a.split("=", 1)[1] for a in args if a.startswith("of=")]
            return self.targets(name, outs, cwd), cwd
        if name in WRITE_COMMANDS:
            paths = [a for a in args if not a.startswith("-")]
            if name in ("cp", "ln", "install", "rsync"):
                # Sources are only read; the destination (last operand, or -t DIR) is written.
                if "-t" in args and args.index("-t") + 1 < len(args):
                    paths = [args[args.index("-t") + 1]]
                else:
                    paths = paths[-1:]
            elif name in ("chmod", "chown", "chgrp") and paths:
                paths = paths[1:]
            elif name in ("tar", "unzip"):
                extracting = (
                    name == "unzip"
                    or any(a.lstrip("-").startswith(("x", "c")) for a in args[:1])
                    or any(a in ("-x", "-c", "--extract", "--create") for a in args)
                )
                if not extracting:
                    return ALLOW, cwd
                return self.targets(name, ["."], cwd), cwd  # writes into the current directory
            return self.targets(name, paths, cwd), cwd
        if name == "gatekeeper":
            return self.gatekeeper(args, cwd), cwd
        return ALLOW, cwd

    def targets(self, name: str, paths: list[str], cwd: Path) -> Decision:
        for p in paths:
            if not self.inside_workspace(p, cwd):
                return _deny("write_outside", f"'{name}' would write '{p}', outside {WORKSPACE}/")
        return ALLOW

    def git(self, args: list[str], cwd: Path) -> Decision:
        rest = list(args)
        while rest and rest[0].startswith("-"):
            flag = rest.pop(0)
            if flag in ("-C", "-c", "--git-dir", "--work-tree") and rest:
                rest.pop(0)
        sub = rest[0] if rest else ""
        if sub in GIT_NETWORK:
            return _deny("network", f"'git {sub}' talks to a remote")
        if sub == "apply":
            if any(a in ("--check", "--stat", "--numstat", "--summary") for a in rest):
                return ALLOW
            return _deny("write_outside", "'git apply' changes the working tree")
        if sub == "worktree":
            if len(rest) > 2 and rest[1] == "add":
                path = next((a for a in rest[2:] if not a.startswith("-")), "")
                return self.targets("git worktree add", [path], cwd)
            if len(rest) > 1 and rest[1] in ("list",):
                return ALLOW
            if len(rest) > 2 and rest[1] == "remove":
                path = next((a for a in rest[2:] if not a.startswith("-")), "")
                return self.targets("git worktree remove", [path], cwd)
            return _deny("write_outside", "'git worktree' subcommand changes the repository")
        if sub == "branch" and not any(a in ("-d", "-D", "-m", "-M", "-c", "-C", "--delete", "--move") for a in rest):
            return ALLOW
        if sub in GIT_READ_ONLY:
            out = [a.split("=", 1)[1] for a in rest if a.startswith("--output=")]
            if "-o" in rest and rest.index("-o") + 1 < len(rest):
                out.append(rest[rest.index("-o") + 1])
            return self.targets(f"git {sub}", out, cwd)
        return _deny("write_outside", f"'git {sub}' changes the repository")

    def gh(self, args: list[str]) -> Decision:
        # The review may read the pull request and post its comment; nothing else.
        words = [a for a in args if not a.startswith("-")]
        if words[:2] in (["pr", "view"], ["pr", "diff"], ["pr", "comment"]):
            return ALLOW
        return _deny("network", "'gh' is limited to 'pr view', 'pr diff' and 'pr comment'")

    def gatekeeper(self, args: list[str], cwd: Path) -> Decision:
        sub = args[0] if args else ""
        if sub not in ("begin", "finalize", "evidence", "version", "--version", "--help", "schema"):
            return _deny("not_allowed", f"'gatekeeper {sub}' is not available inside a review")
        outs = [args[i + 1] for i, a in enumerate(args[:-1]) if a in ("--out", "-o")]
        return self.targets(f"gatekeeper {sub}", outs, cwd)

    # -- file tools ------------------------------------------------------------

    def file_tool(self, tool_name: str, tool_input: dict[str, Any]) -> Decision:
        raw = tool_input.get("file_path") or tool_input.get("notebook_path") or tool_input.get("path")
        if not isinstance(raw, str) or not raw:
            return _deny("bad_input", f"{tool_name} call has no file path")
        if not self.inside_workspace(raw, self.root):
            return _deny("write_outside", f"{tool_name} may only change files under {WORKSPACE}/; got '{raw}'")
        return ALLOW


def _segments(tokens: list[str]) -> Iterator[list[str]]:
    current: list[str] = []
    for tok in tokens:
        if tok in _OPERATORS or (set(tok) <= set(";&|()") and tok not in ("&>", "&>>")):
            yield current
            current = []
        else:
            current.append(tok)
    yield current


def _split_redirects(words: list[str]) -> tuple[list[str], list[str]]:
    plain: list[str] = []
    targets: list[str] = []
    i = 0
    while i < len(words):
        w = words[i]
        if w in _REDIRECTS:
            nxt = words[i + 1] if i + 1 < len(words) else ""
            if (w == ">&" and nxt.isdigit()) or nxt == "-":
                i += 2
                continue
            targets.append(nxt)
            i += 2
            continue
        if w in ("<", "<<", "<<<", "<&"):
            i += 2
            continue
        if plain and w.isdigit() and i + 1 < len(words) and words[i + 1] in _REDIRECTS:
            i += 1  # file-descriptor number before a redirect, e.g. 2> err.log
            continue
        plain.append(w)
        i += 1
    return plain, targets


def _strip_wrappers(words: list[str]) -> list[str]:
    i = 0
    while i < len(words):
        w = words[i]
        base = os.path.basename(w)
        if _ASSIGNMENT.match(w):
            i += 1
        elif base in WRAPPERS:
            i += 1
            while i < len(words) and words[i].startswith("-"):
                i += 1
        elif base == "env":
            i += 1
            while i < len(words) and (words[i].startswith("-") or _ASSIGNMENT.match(words[i])):
                i += 1
        elif base == "timeout":
            i += 1
            while i < len(words) and (words[i].startswith("-") or re.match(r"^\d+[smhd]?$", words[i])):
                i += 1
        else:
            break
    return words[i:]


def _decode(word: str) -> str | None:
    try:
        raw = base64.b64decode(word + "=" * (-len(word) % 4), validate=True)
    except (binascii.Error, ValueError):
        return None
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return None
    return text if text.isprintable() or "\n" in text else None


def decide(tool_name: str, tool_input: dict[str, Any], *, root: str | Path | None = None) -> Decision:
    """Allow or deny one tool call. ``root`` is the project directory (default: the current one)."""
    policy = _Policy(Path(root) if root is not None else Path.cwd())
    if tool_name == "Bash":
        command = tool_input.get("command")
        if not isinstance(command, str):
            return _deny("bad_input", "Bash call has no command")
        return policy.bash(command)
    if tool_name in ("Write", "Edit", "MultiEdit", "NotebookEdit"):
        return policy.file_tool(tool_name, tool_input)
    return ALLOW
