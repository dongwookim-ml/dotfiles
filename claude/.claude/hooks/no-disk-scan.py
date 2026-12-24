#!/usr/bin/env python3
"""PreToolUse hook: refuse scans that walk a whole shared disk.

On 2026-11-05 a stray `find /` held seoul's NFS-exported /data at 100% for 9
hours and stopped training on other machines. This catches slips, it is not a
sandbox: whatever it cannot parse is allowed.
"""
from functools import lru_cache
from itertools import takewhile
import json
import posixpath
import re
import sys

MAX_DEPTH = 3
NETWORK_FS = {'nfs', 'nfs4', 'cifs', 'smb3', 'lustre', 'beegfs'}
ONE_FS_FLAGS = {'-xdev', '-mount', '--one-file-system'}

# Scanner name -> flags whose value limits how deep it walks.
RG_DEPTH = {'-d', '--max-depth'}
SCANNERS = {
    'find': {'-maxdepth'}, 'tree': {'-L'}, 'rg': RG_DEPTH, 'fd': RG_DEPTH, 'fdfind': RG_DEPTH,
    'du': set(), 'ncdu': set(), 'ls': set(),
    'grep': set(), 'egrep': set(), 'fgrep': set(), 'rgrep': set(),
}
GREP_RECURSES = r'-[^-]*[rR]|--recursive$'
RECURSE_FLAG = {'ls': r'-[^-]*R|--recursive$', 'grep': GREP_RECURSES,
                'egrep': GREP_RECURSES, 'fgrep': GREP_RECURSES}
GREPS = {'grep', 'egrep', 'fgrep', 'rgrep', 'rg'}
VALUE_FLAGS = {'-e', '--regexp', '-g', '--glob', '-t', '--type', '--type-not',
               '--include', '--exclude', '--exclude-dir'}

# Words that run the command after them, and shells that run text.
PREFIXES = set('sudo timeout nice ionice time env command exec nohup setsid stdbuf xargs srun '
               'if then elif else do while until { !'.split())
SHELLS = set('bash sh zsh dash ksh su'.split())
ASSIGNMENT = re.compile(r'\w+=')
TAKES_VALUE = re.compile(r'-\w$|--[\w-]+$')
SSH_OPTIONS = re.compile(r'(?:-[bcDEeFIiJLlmOopQRSWw] \S+ |-\S+ )*\S* ?')
SSH_RUNS_BODY = re.compile(r'(?:^|[\s(])ssh\s+(?:-\S+\s+)*\S+\s*$')

HEREDOC = re.compile(r"""(?<!<)<<-?[ \t]*\\?(['"]?)([\w.-]+)\1([^\n]*)\n(?:.*?\n)??[ \t]*\2[ \t]*(?=\n|$)""", re.S)
SUBSTITUTION = re.compile(r"""(?<!\\)\$\(((?:'[^']*'|"[^"]*"|[^()'"])*)|(?<!\\)`([^`]*)`""")
TOKEN = re.compile(r"""
    (?P<skip>  (?:[ \t]|\\\n)+ | (?<![^\s;&|()`])\#[^\n]* )
  | (?P<redir> \d*[<>]+&?[ \t]*(?:'[^']*'|"[^"]*"|[^\s;&|()`'"<>]*) )
  | (?P<sep>   [;&|()`\n] )
  | (?P<part>  '[^']*' | "(?:SUB|(?!SUB)\$|[^"\\$]|\\.)*" | \\. | (?:SUB|[^\s;&|()`'"\\<>])+ )
""".replace('SUB', r"""\$\((?:'[^']*'|"[^"]*"|[^()'"])*\)"""), re.X | re.S)


def strip_heredoc(m):
    """Drop a heredoc body, unless a shell will run it."""
    line = m.string[:m.start()].replace('\\\n', ' ').rsplit('\n', 1)[-1]
    names = {posixpath.basename(w) for w in re.split(r"""[\s;&|()'"]+""", line)}
    if SHELLS & names or SSH_RUNS_BODY.search(line):
        head, _, body = m.group(0).partition('\n')
        return head + '\n' + HEREDOC.sub(strip_heredoc, body)
    return m.group(3)


def parse(src):
    """Split shell text into simple commands, each a list of words."""
    cmds, words, word = [], [], None
    for m in TOKEN.finditer(HEREDOC.sub(strip_heredoc, src) + '\n'):
        kind, text = m.lastgroup, m.group()
        if kind == 'part':
            if text[0] != "'":
                for a, b in SUBSTITUTION.findall(text):
                    cmds += parse(a or b)
            if text[0] not in '\'"\\' and '**/' in text:
                cmds.append(['**', text])  # zsh walks this itself, whatever the command
            if text[0] in '\'"':
                text = text[1:-1].replace('\\"', '"')
            word = (word or '') + text.lstrip('\\')
            continue
        if word is not None:
            words.append(word)
            word = None
        if kind == 'sep' and words:
            cmds.append(words)
            words = []
    return cmds


@lru_cache()
def shared_disks():
    disks = {'/data', '/data_seoul'}
    try:
        with open('/proc/mounts') as mounts:
            for line in mounts:
                point, fstype = line.split()[1:3]
                if fstype in NETWORK_FS and point != '/':
                    disks.add(point)
    except OSError:  # no /proc on macOS
        pass
    return disks


def resolve(word, cwd):
    """Absolute path of a word, without a trailing glob. An unknown cwd counts as `~`."""
    path = re.sub(r'(?:/?\*)+/?$', '', posixpath.join(cwd or '~', word))
    return '/' + posixpath.normpath(path or '/').lstrip('/')


def is_root(path):
    """A shared disk, a parent of one, or a directory just below one, such as /data/<user>."""
    disks = shared_disks()
    return (any((d + '/').startswith(path.rstrip('/') + '/') for d in disks)
            or (posixpath.dirname(path) in disks and not posixpath.splitext(path)[1]))


def scanned_words(name, args):
    """The words naming what a scanner walks. Empty means the working directory."""
    if name == 'find':
        return list(takewhile(lambda a: a[:1] != '-', [a for a in args if a not in ('-H', '-L', '-P')]))
    plain = [a for i, a in enumerate(args) if a[:1] != '-' and not a.isdigit()
             and not (name in GREPS and i and args[i - 1] in VALUE_FLAGS)]
    takes_pattern = name in GREPS or name in ('fd', 'fdfind')
    return plain[1:] if takes_pattern and not {'-e', '--regexp', '--files'}.intersection(args) else plain


def scanner_hit(name, args, cwd):
    if name in RECURSE_FLAG and not any(re.match(RECURSE_FLAG[name], a) for a in args):
        return None
    for i, a in enumerate(args):
        flag, _, value = a.partition('=')
        if flag in SCANNERS[name]:
            value = value or ''.join(args[i + 1:i + 2])
            if value.isdigit() and int(value) <= MAX_DEPTH:
                return None
    one_fs = any(a in ONE_FS_FLAGS or (name in ('du', 'ncdu') and re.match(r'-[^-]*x', a)) for a in args)
    for word in scanned_words(name, args) or ['.']:
        path = resolve(word, cwd)
        # A glob such as /* names /data itself, so staying on one filesystem doesn't help.
        if is_root(path) and not (one_fs and path == '/' and '*' not in word):
            return '{} {}'.format(name, word)
    return None


def command_hit(words, cwd):
    """Step over wrappers to the real command, and look inside any shell text."""
    if words[0] == '**':
        return words[1] if is_root(resolve(words[1].split('**')[0], cwd)) else None
    for k, word in enumerate(words):
        if word[:1] in ('-', '$') or word[:1].isdigit() or ASSIGNMENT.match(word):
            continue
        name, rest = posixpath.basename(word), words[k + 1:]
        if name in SCANNERS:
            return scanner_hit(name, rest, cwd)
        if name == 'ssh':
            return text_hit(SSH_OPTIONS.sub('', ' '.join(rest), count=1), cwd)
        if name in ('eval', 'watch'):
            return text_hit(' '.join(rest), cwd)
        if name in SHELLS:
            for i, a in enumerate(rest):
                if re.match(r'-\w*c$', a):
                    return text_hit(''.join(rest[i + 1:i + 2]), cwd)
            return None
        if name == 'command' and rest[:1] in (['-v'], ['-V']):
            return None
        if name not in PREFIXES and not (k and TAKES_VALUE.match(words[k - 1])):
            return None
    return None


def text_hit(src, cwd):
    """What shell text would scan, such as `find /`, or None."""
    for words in parse(src):
        if words[0] == 'cd':
            cwd = resolve(words[1], cwd) if words[1:] else None
            continue
        hit = command_hit(words, cwd)
        if hit:
            return hit
    return None


def tool_hit(tool, args, cwd):
    if tool == 'Grep':
        word = args.get('path') or '.'
    elif tool == 'Glob' and '**' in args.get('pattern', ''):
        word = posixpath.join(args.get('path') or '.', re.split(r'[*?\[{]', args['pattern'])[0])
    else:
        return None
    return '{} {}'.format(tool, word) if is_root(resolve(word, cwd)) else None


def main():
    try:
        payload = json.load(sys.stdin)
        tool, args, cwd = payload.get('tool_name'), payload.get('tool_input') or {}, payload.get('cwd')
        if tool in ('Bash', 'mcp__slurm__run_command'):
            hit = text_hit(args['command'], cwd)
        else:
            hit = tool_hit(tool, args, cwd)
    except Exception:  # never let a parsing bug stop a command
        return
    if hit:
        reason = (
            'Blocked: `{}` walks a whole shared disk. A stray `find /` once held seoul\'s NFS disk '
            'at 100% for 9 hours and stopped training on other machines. Look in a named directory, '
            'use `which` or `npm ls`, or bound find with `-maxdepth {}` or less (`-xdev` also works '
            'for /). Do not reword the command to get past this hook. If a whole-disk scan is really '
            'needed, ask the user to run it in their own terminal.'
        ).format(hit, MAX_DEPTH)
        print(json.dumps({'hookSpecificOutput': {
            'hookEventName': 'PreToolUse',
            'permissionDecision': 'deny',
            'permissionDecisionReason': reason,
        }}))


if __name__ == '__main__':
    main()
