//! The names that highlight.js (the highlighter of the React app, version 11.11.1) colors as
//! `built_in`. The lists are its `built_in` keywords, sorted for `binary_search`.

/// Python functions and types.
pub const PYTHON: &[&str] = &[
    "__import__", "abs", "all", "any", "ascii", "bin", "bool", "breakpoint", "bytearray", "bytes", "callable",
    "chr", "classmethod", "compile", "complex", "delattr", "dict", "dir", "divmod", "enumerate", "eval",
    "exec", "filter", "float", "format", "frozenset", "getattr", "globals", "hasattr", "hash", "help", "hex",
    "id", "input", "int", "isinstance", "issubclass", "iter", "len", "list", "locals", "map", "max",
    "memoryview", "min", "next", "object", "oct", "open", "ord", "pow", "print", "property", "range", "repr",
    "reversed", "round", "set", "setattr", "slice", "sorted", "staticmethod", "str", "sum", "super", "tuple",
    "type", "vars", "zip",
];

/// Shell builtins and common programs.
pub const SHELL: &[&str] = &[
    "alias", "arch", "autoload", "b2sum", "base32", "base64", "basename", "bg", "bind", "bindkey", "break",
    "builtin", "bye", "caller", "cap", "cat", "cd", "chcon", "chdir", "chgrp", "chmod", "chown", "chroot",
    "cksum", "clone", "comm", "command", "comparguments", "compcall", "compctl", "compdescribe", "compfiles",
    "compgroups", "compquote", "comptags", "comptry", "compvalues", "continue", "cp", "csplit", "cut", "date",
    "dd", "declare", "df", "dir", "dircolors", "dirname", "dirs", "disable", "disown", "du", "echo", "echotc",
    "echoti", "emulate", "enable", "env", "eval", "exec", "exit", "expand", "export", "expr", "factor", "fc",
    "fg", "float", "fmt", "fold", "functions", "getcap", "getln", "getopts", "groups", "hash", "head", "help",
    "history", "hostid", "id", "integer", "jobs", "join", "kill", "let", "limit", "link", "ln", "local", "log",
    "logname", "logout", "ls", "mapfile", "md5sum", "mkdir", "mkfifo", "mknod", "mktemp", "mv", "nice", "nl",
    "noglob", "nohup", "nproc", "numfmt", "od", "paste", "pathchk", "pinky", "popd", "pr", "print", "printenv",
    "printf", "ptx", "pushd", "pushln", "pwd", "read", "readarray", "readlink", "readonly", "realpath",
    "rehash", "return", "rm", "rmdir", "runcon", "sched", "seq", "set", "setcap", "setopt", "sha1sum",
    "sha224sum", "sha256sum", "sha384sum", "sha512sum", "shift", "shopt", "shred", "shuf", "sleep", "sort",
    "source", "split", "stat", "stdbuf", "stty", "sudo", "sum", "suspend", "sync", "tac", "tail", "tee",
    "test", "timeout", "times", "touch", "tr", "trap", "truncate", "tsort", "tty", "ttyctl", "type", "typeset",
    "ulimit", "umask", "unalias", "uname", "unexpand", "unfunction", "unhash", "uniq", "unlimit", "unlink",
    "unset", "unsetopt", "uptime", "users", "vared", "vdir", "wait", "wc", "whence", "where", "which", "who",
    "whoami", "yes", "zcompile", "zformat", "zftp", "zle", "zmodload", "zparseopts", "zprof", "zpty",
    "zregexparse", "zsocket", "zstyle", "ztcp",
];

/// JavaScript and TypeScript functions. A class name (`Map`) has another color.
pub const SCRIPT: &[&str] = &[
    "clearInterval", "clearTimeout", "decodeURI", "decodeURIComponent", "encodeURI", "encodeURIComponent",
    "escape", "eval", "exports", "isFinite", "isNaN", "parseFloat", "parseInt", "require", "setInterval",
    "setTimeout", "unescape",
];

/// Go functions.
pub const GO: &[&str] = &[
    "append", "cap", "close", "complex", "copy", "delete", "imag", "len", "make", "new", "panic", "print",
    "println", "real", "recover",
];
