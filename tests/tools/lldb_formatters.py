"""Checks the lldb formatter for `str` against string literals stored in a -g build.

Run inside lldb (no process is started, so no debugger permission is needed):
    lldb --batch -o "command script import tools/lldb/soarer_lldb.py" \
         -o "command script import tests/tools/lldb_formatters.py" -o "check_str BINARY"
"""
import lldb

import soarer_lldb


def find_literal(target, text):
    """File address of the str object whose bytes are `text` (literals are static)."""
    needle = text.encode()
    for module in target.module_iter():
        for sec in module.section_iter():
            for sub in [sec] + [sec.GetSubSectionAtIndex(i) for i in range(sec.GetNumSubSections())]:
                data = sub.GetSectionData()
                if not data.IsValid() or data.GetByteSize() == 0:
                    continue
                err = lldb.SBError()
                raw = data.ReadRawData(err, 0, data.GetByteSize())
                if not err.Success() or raw is None:
                    continue
                i = raw.find(needle + b"\0")
                while i >= 24:
                    n = int.from_bytes(raw[i - 8:i], "little")
                    if n == len(needle):
                        return sub.GetFileAddress() + i - 24
                    i = raw.find(needle + b"\0", i + 1)
    return None


def check_str(debugger, command, result, internal_dict):
    target = debugger.CreateTarget(command.strip())
    str_type = target.FindFirstType("str")
    ok = str_type.IsValid()
    for text in ("brave",):
        addr = find_literal(target, text)
        if addr is None:
            print(f"FAIL literal {text!r} not found")
            ok = False
            continue
        # a `str *` variable holding the literal's address, as in a real program
        data = lldb.SBData.CreateDataFromUInt64Array(target.GetByteOrder(), target.GetAddressByteSize(), [addr])
        v = target.CreateValueFromData("s", data, str_type.GetPointerType())
        got = soarer_lldb.str_summary(v, {})
        want = '"' + text.replace('"', '\\"') + '"'
        print(("ok  " if got == want else "FAIL") + f" str summary {got} (want {want})")
        ok = ok and got == want
    print("lldb formatters: " + ("ok" if ok else "FAILED"))


def __lldb_init_module(debugger, internal_dict):
    debugger.HandleCommand(f"command script add -f {__name__}.check_str check_str")
