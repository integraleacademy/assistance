"""Isolated JSON snapshots that reuse unchanged, read-only cached subtrees."""
import copy
import json


_MISSING = object()


def write_compact_json(data, stream):
    """Keep the original file format, encoding large tables one row at a time.

    JSONEncoder.encode uses the accelerated encoder. Encoding the whole file
    in one call would also work but would allocate a second full JSON string.
    """
    encoder = json.JSONEncoder(ensure_ascii=False, separators=(",", ":"))
    if not isinstance(data, dict) or not all(type(k) is str for k in data):
        for chunk in encoder.iterencode(data):
            stream.write(chunk)
        return
    stream.write("{")
    for i, (key, value) in enumerate(data.items()):
        if i:
            stream.write(",")
        stream.write(encoder.encode(key))
        stream.write(":")
        if type(value) is list:
            stream.write("[")
            for j, row in enumerate(value):
                if j:
                    stream.write(",")
                stream.write(encoder.encode(row))
            stream.write("]")
        else:
            # Maps of attachments or scores can also span many megabytes.
            for chunk in encoder.iterencode(value):
                stream.write(chunk)
    stream.write("}")


def mutable_copy(value, memo=None):
    """Copy JSON trees without dispatching deepcopy for every key and scalar."""
    kind = type(value)
    if kind in (str, int, float, bool, type(None)):
        return value
    if memo is None:
        memo = {}
    if id(value) in memo:
        return memo[id(value)]
    if kind is dict:
        result = memo[id(value)] = {}
        for k, item in value.items():
            result[k] = mutable_copy(item, memo)
        return result
    if kind is list:
        result = memo[id(value)] = []
        for item in value:
            result.append(mutable_copy(item, memo))
        return result
    return copy.deepcopy(value, memo)


def storage_snapshot(value, previous=_MISSING):
    """Copy mutable input, sharing only objects from the previous snapshot.

    Callers still receive independent mutable data from load_data(). On save,
    unchanged contact histories need not be allocated for a third time. Neither
    the previous snapshot nor the caller's containers are ever modified here.
    """
    if type(value) is dict:
        old = previous if type(previous) is dict else {}
        result = {key: storage_snapshot(item, old.get(key, _MISSING))
                  for key, item in value.items()}
        if (type(previous) is dict and list(result) == list(old)
                and all(item is old[key] for key, item in result.items())):
            return previous
        return result
    if type(value) is list:
        old = previous if type(previous) is list else []
        result = [storage_snapshot(item, old[i] if i < len(old) else _MISSING)
                  for i, item in enumerate(value)]
        if (type(previous) is list and len(result) == len(old)
                and all(item is old[i] for i, item in enumerate(result))):
            return previous
        return result
    if type(value) is float:
        # Preserve signed zero as well as the exact serialized numeric type.
        return previous if type(previous) is float and value.hex() == previous.hex() else value
    if type(value) in (str, int, bool, type(None)):
        # bool/int and int/float compare equal in Python but differ in JSON.
        return previous if type(value) is type(previous) and value == previous else value
    # Preserve the legacy deepcopy contract for other serializable Python types.
    return copy.deepcopy(value)


class ConcurrentEdit(RuntimeError):
    """Two writers changed the same value and neither change is safe to guess."""


class WorkingData(dict):
    """Keep the original immutable snapshot by reference, outside the JSON."""
    def __init__(self, snapshot):
        super().__init__(mutable_copy(snapshot))
        self.base = snapshot

    def __deepcopy__(self, memo):
        result = type(self).__new__(type(self))
        memo[id(self)] = result
        result.base = self.base
        result.update(copy.deepcopy(dict(self), memo))
        return result


def _index(rows):
    by_id = {}
    for row in rows:
        key = row.get("id") if isinstance(row, dict) else None
        if type(key) not in (int, str) or key == "" or key in by_id:
            raise ConcurrentEdit()
        by_id[key] = row
    return by_id


def _same_json(left, right):
    """Distinguish True, 1, 1.0 and signed zeros inside stale snapshots."""
    if left is right:
        return True
    if type(left) is not type(right) or left != right:
        return False
    if type(left) is dict:
        return all(_same_json(value, right[key]) for key, value in left.items())
    if type(left) is list:
        return all(_same_json(a, b) for a, b in zip(left, right))
    return type(left) is not float or left.hex() == right.hex()


def reconcile(base, proposed, current):
    """Three-way reconciliation of stale JSON writes under the writer lock.

    No fuzzy identity matching. A delete vs edit, divergent field edits and
    ambiguous lists produce a conflict before replacing either file.
    """
    if base is current or _same_json(proposed, current) or _same_json(current, base):
        return proposed
    if _same_json(proposed, base):
        return current
    if all(isinstance(value, dict) for value in (base, proposed, current)):
        merged = {}
        for key in dict.fromkeys((*proposed, *current)):
            value = reconcile(base.get(key, _MISSING), proposed.get(key, _MISSING),
                              current.get(key, _MISSING))
            if value is not _MISSING:
                merged[key] = value
        return merged
    if all(isinstance(value, list) for value in (base, proposed, current)):
        old, new, saved = map(_index, (base, proposed, current))
        # Callback preservation can rebuild an already committed history
        # in a different order when events have the same timestamp.
        if _same_json(new, saved):
            return current
        merged = reconcile(old, new, saved)
        # Keep the committed sequence; insert local additions next to their
        # nearest surviving successor. Never resurrect a removed identifier.
        order = [key for key in saved if key in merged]
        common = set(order).intersection(new)
        if [k for k in order if k in common] != [k for k in new if k in common]:
            raise ConcurrentEdit()
        before = {}
        pending = []
        for key in new:
            if key not in merged:
                continue
            if key in common:
                before[key], pending = pending, []
            else:
                pending.append(key)
        rows = []
        for key in order:
            rows.extend(merged[k] for k in before.get(key, ()))
            rows.append(merged[key])
        rows.extend(merged[k] for k in pending)
        return rows
    raise ConcurrentEdit()
