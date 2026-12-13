"""lldb formatters for Soarer programs built with `soarer build -g`.

Shows `str` values as text, lists with their elements, and optionals as their value or
`empty`. `soarer debug` loads this automatically; by hand:

    (lldb) command script import /path/to/soarer/tools/lldb/soarer_lldb.py
"""
import lldb

MAX_TEXT = 200
MAX_ITEMS = 100


def _address(valobj):
    """Address of the object a reference-typed value points at."""
    t = valobj.GetType()
    if t.IsPointerType():
        return valobj.GetValueAsUnsigned(0)
    a = valobj.GetLoadAddress()
    if a == lldb.LLDB_INVALID_ADDRESS:
        a = valobj.GetAddress().GetFileAddress()
    return a


def _read(valobj, addr, n):
    """Bytes from a live process or core file, or from the executable itself (static data)."""
    err = lldb.SBError()
    process = valobj.GetProcess()
    if process.IsValid():
        data = process.ReadMemory(addr, n, err)
    else:
        target = valobj.GetTarget()
        data = target.ReadMemory(target.ResolveFileAddress(addr), n, err)
    return data if err.Success() else None


def _read_u64(valobj, addr):
    data = _read(valobj, addr, 8)
    return int.from_bytes(data, "little") if data is not None and len(data) == 8 else None


def _str_text(valobj):
    addr = _address(valobj)
    if not addr:
        return None
    n = _read_u64(valobj, addr + 16)
    if n is None or n > (1 << 34):
        return None
    shown = min(n, MAX_TEXT)
    data = _read(valobj, addr + 24, shown) if shown else b""
    if data is None:
        return None
    text = data.decode("utf-8", errors="replace")
    text = text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n").replace("\t", "\\t")
    return '"' + text + ('..."' if n > shown else '"') + (f" ({n} bytes)" if n > shown else "")


def str_summary(valobj, internal_dict):
    t = _str_text(valobj)
    return t if t is not None else "<invalid str>"


class ListProvider:
    """Children of a List<T>: its elements."""

    def __init__(self, valobj, internal_dict):
        self.valobj = valobj
        self.update()

    def update(self):
        self.count = 0
        self.data = None
        self.elem_type = None
        obj = self.valobj.Dereference() if self.valobj.GetType().IsPointerType() else self.valobj
        if not obj.IsValid() or _address(self.valobj) == 0:
            return False
        length = obj.GetChildMemberWithName("len").GetValueAsSigned(0)
        data = obj.GetChildMemberWithName("data")
        if not data.IsValid() or length < 0:
            return False
        self.count = min(length, MAX_ITEMS)
        self.data = data.GetValueAsUnsigned(0)
        self.elem_type = data.GetType().GetPointeeType()
        return False

    def num_children(self):
        return self.count

    def get_child_index(self, name):
        try:
            return int(name.strip("[]"))
        except ValueError:
            return -1

    def get_child_at_index(self, i):
        if i < 0 or i >= self.count or not self.data:
            return None
        size = self.elem_type.GetByteSize()
        return self.valobj.CreateValueFromAddress(f"[{i}]", self.data + i * size, self.elem_type)

    def has_children(self):
        return True


def _short(v):
    s = v.GetSummary()
    if s:
        return s
    val = v.GetValue()
    return val if val is not None else v.GetTypeName()


def list_summary(valobj, internal_dict):
    if _address(valobj) == 0:
        return "<null>"
    raw = valobj.GetNonSyntheticValue()
    obj = raw.Dereference() if raw.GetType().IsPointerType() else raw
    n = obj.GetChildMemberWithName("len").GetValueAsSigned(0)
    items = []
    for i in range(min(n, 8)):
        c = valobj.GetChildAtIndex(i)
        items.append(_short(c))
    more = ", ..." if n > 8 else ""
    return f"len={n} [" + ", ".join(items) + more + "]"


def optional_summary(valobj, internal_dict):
    has = valobj.GetChildMemberWithName("has_value")
    if not has.IsValid():
        return None
    if has.GetValueAsUnsigned(0) == 0:
        return "empty"
    return _short(valobj.GetChildMemberWithName("value"))


def object_summary(valobj, internal_dict):
    """Objects: show the first few fields inline (`Hero { name: "Ada", hp: 97 }`)."""
    if _address(valobj) == 0:
        return "empty"
    obj = valobj.Dereference() if valobj.GetType().IsPointerType() else valobj
    parts = []
    for i in range(obj.GetNumChildren()):
        c = obj.GetChildAtIndex(i)
        if c.GetName() == "refs":
            continue
        if len(parts) == 4:
            parts.append("...")
            break
        parts.append(f"{c.GetName()}: {_short(c)}")
    return "{ " + ", ".join(parts) + " }"


def __lldb_init_module(debugger, internal_dict):
    m = __name__
    debugger.HandleCommand(f"type summary add -F {m}.str_summary str")
    debugger.HandleCommand(f'type synthetic add -x "^List<.+>$" -l {m}.ListProvider')
    debugger.HandleCommand(f'type summary add -x "^List<.+>$" -e -F {m}.list_summary')
    debugger.HandleCommand(f'type summary add -x "^.+\\?$" -F {m}.optional_summary')
    debugger.HandleCommand("type category enable default")
