# Python Matcher Nodes
import builtins
import dataclasses
import json
import numbers
from dataclasses import dataclass
from enum import Enum
from typing import Any, Union
import typing as ty
from unittest import case
from collections import defaultdict

import libcst

from .iso_registry import IsoRegistry
try:
    from ..parser.python import serialize_dc
except ImportError:
    from ..parser import serialize_dc


# Types of data: Value, Grammar, Result, Payload


class TypeDescStrategy(str, Enum):
    ROOT = "ROOT"
    ALL = "ALL"  # self and children
    TRANSPARENT = "TRANSPARENT"  # children, but not itself


class MatchError(Exception):
    def __init__(self, message, klass, path, stack, **params):
        super().__init__(f"({klass}) {message}\n{params}\n{stack}")
        # self.klass = klass
        # self.path = path
        # self.params = params

    # @property
    # def message(self):
    #     raise 11
    #     params = "\n".join([f"{k}: {v}" for k, v in self.params.items()])
    #     return f"({self.klass}) {self.message}\nPath: {self.path}\n{params}"


# 1. The Metaclass (The Interceptor)
class TypeDescriptionMeta(type):
    def __new__(mcs, name, bases, namespace, _type_desc_strategy=TypeDescStrategy.ALL, **kwargs):
        # Create the class object
        cls = super().__new__(mcs, name, bases, namespace, **kwargs)

        # Set the flag explicitly on THIS class's __dict__
        cls._type_desc_strategy = _type_desc_strategy
        return cls


@dataclass
class Node(metaclass=TypeDescriptionMeta, _type_desc_strategy=TypeDescStrategy.ROOT):  # noqa

    def __post_init__(self):
        import traceback
        stack = traceback.extract_stack()
        self._stack = stack

    def is_final(self):
        """
        returns True if this node is a 'final object',
        i.e. represents a type with just one element
        """
        raise NotImplementedError()

    def forwards(self, *, value, path=None):
        """returns result, payload"""
        raise NotImplementedError()

    def backwards(self, *, result, payload, path=None):
        """returns value"""
        raise NotImplementedError()

    def to_funnel(self, *, value, path=None):
        if True:  # I'd like to lint it, lint it...
            raise NotImplementedError()
        yield

    def _error(self, message, path, **params):
        return MatchError(message, self.__class__.__name__, path, stack=self._stack, **params)


@dataclass
class MatchAny(Node):
    def is_final(self):
        return False

    def _check_type(self, value, path):
        pass

    def forwards(self, *, value, path=None):
        self._check_type(value, path)
        return value, None

    def backwards(self, *, result, payload, path=None):
        if payload is not None:
            raise self._error(
                f"Payload must be null",
                path=path,
                payload=payload
            )
        return result

    def to_funnel(self, *, value, path=None):
        yield from []


@dataclass
class MatchStringAny(MatchAny):
    def _check_type(self, value, path):
        if not isinstance(value, str):
            raise self._error(
                "Not a string",
                path=path
            )


@dataclass
class MatchNumberAny(MatchAny):
    def _check_type(self, value, path):
        if not isinstance(value, numbers.Number):
            raise self._error(
                "Not a number",
                path=path
            )


@dataclass
class MatchBoolAny(MatchAny):
    def _check_type(self, value, path):
        if not isinstance(value, bool):
            raise self._error(
                "Not a boolean",
                path=path
            )


@dataclass
class MatchFunnel(MatchAny):
    def to_funnel(self, *, value, path=None):
        yield value


@dataclass
class MatchFunnelKeys(MatchAny):
    def to_funnel(self, *, value, path=None):
        if not isinstance(value, dict):
            raise self._error(
                "Not an object",
                path=path
            )
        for k in value.keys():
            yield k


@dataclass
class MatchFunnelType(MatchAny):
    def to_funnel(self, *, value, path=None):
        yield str(type(value))


@dataclass
class MatchNone(Node):
    def is_final(self):
        return True

    def forwards(self, *, value, path=None):
        return None, value

    def backwards(self, *, result, payload, path=None):
        return payload

    def to_funnel(self, *, value, path=None):
        yield from []


@dataclass
class MatchConst(Node):
    value: Any

    def is_final(self):
        return True

    def forwards(self, *, value, path=None):
        return self.value, value

    def backwards(self, *, result, payload, path=None):
        return payload

    def to_funnel(self, *, value, path=None):
        yield self.value


@dataclass
class MatchIfThen(MatchAny):
    cond: Node
    item: Node

    def is_final(self):
        return self.item.is_final()

    def forwards(self, *, value, path=None):
        self.cond.forwards(value=value, path=path)
        return self.item.forwards(value=value, path=path)

    def backwards(self, *, result, payload, path=None):
        return self.item.backwards(result=result, payload=payload, path=path)

    def to_funnel(self, *, value, path=None):
        yield from self.cond.to_funnel(value=value, path=path)
        yield from self.item.to_funnel(value=value, path=path)


@dataclass
class MatchExact(Node):
    exact_value: Any

    def is_final(self):
        return True

    def forwards(self, *, value, path=None):
        if value != self.exact_value:
            raise self._error(
                f"Exact value doesn't match: {value}",
                path=path,
                value=value
            )
        return None, None

    def backwards(self, *, result, payload, path=None):
        return self.exact_value

    def to_funnel(self, *, value, path=None):
        if value != self.exact_value:
            raise self._error(
                f"Exact value doesn't match: {value}",
                path=path,
                value=value
            )
        yield from []


@dataclass
class MatchObjectFull(Node):
    map: dict[str, Node]

    def is_final(self):
        return all((x.is_final() for x in self.map.values()))

    def forwards(self, *, value, path=None):
        if not path:
            path = []
        self._check_type(path, value)
        keys = set(value.keys())
        result = {}
        payload = {}
        for k, g in self.map.items():
            v = self._get_key(path, value, k)
            try:
                result_item, payload_item = g.forwards(
                    value=v,
                    path=path + [k]
                )
                if not g.is_final():
                    result[k] = result_item
                if payload_item is not None:
                    payload[k] = payload_item
                keys.remove(k)
            except MatchError as e:
                raise self._error(
                    f"Key didn't match: {k}",
                    path,
                    key=k
                ) from e
        if keys:
            raise self._error(
                f"Extra keys found: {keys}",
                path,
                extra_keys=keys
            ) from None
        if len(result) == 1:
            result = list(result.values())[0]
        if self.is_final():
            result = None
        return result, payload

    def backwards(self, *, result, payload, path=None):
        if not path:
            path = []
        if not payload:
            payload = {}
        # ...
        # {}
        # {f}
        # {t}
        # {f, t}
        # {f, t, t}
        regular_count = 0
        last_key = None
        for k, v in self.map.items():
            if not v.is_final():
                last_key = k
                regular_count += 1
            if regular_count >= 2:
                break
        match regular_count:
            case 0:
                result = {}
            case 1:
                result = {last_key: result}
            case _:
                pass
        value = {}
        for k, g in self.map.items():
            result_item = result.get(k, None)
            payload_item = payload.get(k, None)
            value[k] = g.backwards(result=result_item, payload=payload_item)
        return value

    def _check_type(self, path, value):
        if type(value) != dict:
            raise self._error(f"Not a dict", path, value=value) from None

    def _get_key(self, path, value, key):
        try:
            return value[key]
        except KeyError:
            raise self._error(
                f"Key missing: {key}",
                path,
                missing_key=key
            ) from None

    def to_funnel(self, *, value, path=None):
        if not path:
            path = []
        self._check_type(path, value)
        keys = set(value.keys())
        for k, g in self.map.items():
            try:
                yield from g.to_funnel(
                    value=self._get_key(path, value, k),
                    path=path + [k]
                )
                keys.remove(k)
            except MatchError as e:
                raise self._error(
                    f"Key didn't match: {k}",
                    path,
                    key=k
                ) from e
        if keys:
            raise self._error(
                f"Extra keys found: {','.join(keys)}",
                path,
                extra_keys=keys
            ) from None


from dataclasses import dataclass, field
from typing import Any

@dataclass
class MatchObjectKeys(Node):
    map: dict[str, Node]
    rest: Node
    # New field for defaults.
    # Example: {"version": 1, "is_active": True}
    defaults: dict[str, Any] = field(default_factory=dict)

    def is_final(self):
        return all((x.is_final() for x in self.map.values()))

    def forwards(self, *, value, path=None):
        if not path:
            path = []
        self._check_type(path, value)

        # We need a copy to track what is consumed
        rest_value = dict(value)
        result = {}
        payload = {}

        for k, g in self.map.items():
            # 1. Determine the value to process
            if k in value:
                v = value[k]
                # If key was present, consume it so it doesn't go to 'rest'
                del rest_value[k]
            elif k in self.defaults:
                # Key missing, but we have a default
                v = self.defaults[k]
            else:
                # Key missing and no default -> Error
                raise self._error(
                    f"Key missing: {k}",
                    path,
                    missing_key=k
                )

            try:
                result_item, payload_item = g.forwards(
                    value=v,
                    path=path + [k]
                )
                if not g.is_final():
                    result[k] = result_item
                if payload_item:
                    payload[k] = payload_item

            except MatchError as e:
                raise self._error(
                    f"Key didn't match: {k}",
                    path,
                    key=k
                ) from e

        # Process the remaining keys
        rest_result_and_payload = self.rest.forwards(
            value=rest_value,
            path=path,
        )

        # Optimization: Implicit unwrapping if only 1 result
        if len(result) == 1:
            result = list(result.values())[0]
        if not result:
            result = None

        return result, {"obj": payload, "rest": rest_result_and_payload}

    def backwards(self, *, result, payload, path=None):
        if not path:
            path = []
        if not payload:
            payload = {}
        if "obj" not in payload:
            payload["obj"] = {}
        if "rest" not in payload:
            payload["rest"] = [None, None]

        # Reconstruction logic logic regarding unwrapping
        regular_count = 0
        last_key = None
        for k, v in self.map.items():
            if not v.is_final():
                last_key = k
                regular_count += 1
            if regular_count >= 2:
                break

        match regular_count:
            case 0:
                result = {}
            case 1:
                # Re-wrap the single result back into a dict
                result = {last_key: result}
            case _:
                pass

        value = {}
        for k, g in self.map.items():
            # Note: We rely on 'result' containing the data, even if it came from a default.
            # If the user wants to strip defaults on save, that requires extra logic here.
            # Currently, this will Explicitly write the default value back to the object.
            result_item = result.get(k, None)
            payload_item = payload["obj"].get(k, None)
            value[k] = g.backwards(result=result_item, payload=payload_item)

        rest_value = self.rest.backwards(result=payload["rest"][0], payload=payload["rest"][1])
        return {**value, **rest_value}

    def _check_type(self, path, value):
        if not isinstance(value, dict):
            raise self._error(f"Not a dict", path, value=value) from None

    def to_funnel(self, *, value, path=None):
        if not path:
            path = []
        self._check_type(path, value)
        rest_value = dict(value)

        for k, g in self.map.items():
            # Funnel logic mirrors forwards logic
            if k in value:
                v = value[k]
                del rest_value[k]
            elif k in self.defaults:
                v = self.defaults[k]
            else:
                raise self._error(
                    f"Key missing: {k}",
                    path,
                    key=k
                )

            try:
                yield from g.to_funnel(
                    value=v,
                    path=path + [k]
                )
            except MatchError as e:
                raise self._error(
                    f"Key didn't match: {k}",
                    path,
                    key=k
                ) from e

        yield from self.rest.to_funnel(value=rest_value, path=path)


@dataclass
class MatchRecord(Node):
    item: Node

    def is_final(self):
        return False

    def forwards(self, *, value, path=None):
        if not path:
            path = []
        self._check_type(path, value)
        result = {}
        payload = {}
        for k, v in value.items():
            try:
                result_item, payload_item = self.item.forwards(
                    value=[k, v],
                    path=path + [k]
                )
                result[k] = result_item
                payload[k] = payload_item
            except MatchError as e:
                raise self._error(
                    f"Element at key didn't match: {k}",
                    path,
                    key=k
                ) from e
        return result, payload

    def backwards(self, *, result, payload, path=None):
        if not path:
            path = []
        if not payload:
            payload = {}
        value = {}
        for k, result_item in result.items():
            try:
                payload_item = payload[k]
            except KeyError:
                payload_item = None
            value[k] = self.item.backwards(
                result=result_item, payload=payload_item, path=path + [k]
            )
        return value

    def _check_type(self, path, value):
        if type(value) != dict:
            raise self._error(f"Not a dict", path, value=value) from None

    def to_funnel(self, *, value, path=None):
        if not path:
            path = []
        self._check_type(path, value)
        for k, v in value.items():
            try:
                yield from self.item.to_funnel(
                    value=[k, v],
                    path=path + [k]
                )
            except MatchError as e:
                raise self._error(
                    f"Element didn't match at key: {k}",
                    path,
                    key=k,
                    value=v,
                    expected=self.item
                ) from e


@dataclass
class MatchArrayFull(Node):
    item: Node

    def is_final(self):
        return False

    def forwards(self, *, value, path=None):
        if not path:
            path = []
        self._check_type(path, value)
        result = []
        payload = []
        for i, v in enumerate(value):
            try:
                result_item, payload_item = self.item.forwards(
                    value=v,
                    path=path + [i]
                )
                result.append(result_item)
                payload.append(payload_item)
            except MatchError as e:
                raise self._error(
                    f"Element at index didn't match: {i}",
                    path,
                    index=i
                ) from e
        if self.item.is_final():
            result = len(result)  # Optimization
        return result, payload

    def backwards(self, *, result, payload, path=None):
        if not path:
            path = []
        if not payload:
            payload = []
        if self.item.is_final():
            if not isinstance(result, int):
                raise self._error(
                    f"Result must be integer",
                    path,
                )
            result = [self.item.backwards(result=None, payload=[*payload[i:], None][0], path=path) for i in range(result)]
        value = []
        for i, result_item in enumerate(result):
            try:
                payload_item = payload[i]
            except IndexError:
                payload_item = None
            value.append(self.item.backwards(
                result=result_item, payload=payload_item, path=path + [i]
            ))
        return value

    def _check_type(self, path, value):
        if type(value) not in [list, tuple]:
            raise self._error(f"Not a list", path, value=value) from None

    def to_funnel(self, *, value, path=None):
        if not path:
            path = []
        self._check_type(path, value)
        for i, v in enumerate(value):
            try:
                yield from self.item.to_funnel(
                    value=v,
                    path=path + [i]
                )
            except MatchError as e:
                raise self._error(
                    f"Element at index didn't match: {i}",
                    path,
                    index=i
                ) from e


@dataclass
class MatchArrayNamed(Node):
    item: Node
    name: Node

    def is_final(self):
        return False

    def forwards(self, *, value, path=None):
        if not path:
            path = []
        self._check_type(path, value)
        pre_result = defaultdict(list)
        for i, v in enumerate(value):
            try:
                name_result, _ = self.name.forwards(
                    value=v,
                    path=[],
                )
            except MatchError:
                pass  # do nothing
            else:
                if name_result is None:
                    continue
                if not isinstance(name_result, str) and not isinstance(name_result, numbers.Number):
                    raise self._error(
                        f"Name not a string or number: {name_result}",
                        path=path,
                    )
                pre_result[name_result].append(v)
        try:
            post_result, post_payload = self.item.forwards(
                value=dict(pre_result),
                path=path
            )
        except MatchError as e:
            raise self._error(
                f"Inner didn't match",
                path,
            ) from e
        return post_result, {"pre": value, "post": post_payload}

    def backwards(self, *, result, payload, path=None):
        if not path:
            path = []
        if not payload:
            payload = {}
        if "pre" not in payload:
            payload["pre"] = []
        if "post" not in payload:
            payload["post"] = None
        value = payload["pre"][:]
        back_value = self.item.backwards(result=result, payload=payload["post"])
        result_value = []
        for i, v in enumerate(value):
            try:
                name_result, _ = self.name.forwards(
                    value=v,
                    path=[],
                )
            except MatchError:
                result_value.append(v)
            else:
                try:
                    current = back_value[name_result]
                except KeyError:
                    pass
                else:
                    result_value.append(current)
                    del back_value[name_result]
        for v in back_value.values():
            result_value.append(v)  # new
        return result_value

    def _check_type(self, path, value):
        if type(value) not in [list, tuple]:
            raise self._error(f"Not a list", path, value=value) from None

    def to_funnel(self, *, value, path=None):
        if not path:
            path = []
        self._check_type(path, value)
        pre_result = defaultdict(list)
        for i, v in enumerate(value):
            try:
                name_result, _ = self.name.forwards(
                    value=v,
                    path=[],
                )
            except MatchError:
                pass  # do nothing
            else:
                if name_result is None:
                    continue
                if not isinstance(name_result, str) and not isinstance(name_result, numbers.Number):
                    raise self._error(
                        f"Name not a string or number: {name_result}",
                        path=path,
                    )
                pre_result[name_result].append(v)
        try:
            yield from self.item.to_funnel(
                value=dict(pre_result),
                path=path
            )
        except MatchError as e:
            raise self._error(
                f"Inner didn't match",
                path,
            ) from e


@dataclass
class MatchNil(Node):
    def is_final(self):
        return True

    def forwards(self, *, value, path=None):
        if not path:
            path = []
        self._check_value(path, value)
        return None, None

    def backwards(self, *, result, payload, path=None):
        if not path:
            path = []
        if payload is not None:
            self._error(
                f"Payload must be empty",
                path=path,
                payload=payload
            )
        return []

    def _check_value(self, path, value):
        if value not in [[], ()]:
            raise self._error(f"Not an empty list", path, value=value) from None

    def to_funnel(self, *, value, path=None):
        if not path:
            path = []
        self._check_value(path, value)
        yield from []


@dataclass
class MatchCons(Node):
    head: Node
    tail: Node

    def is_final(self):
        return self.head.is_final() and self.tail.is_final()

    def forwards(self, *, value, path=None):
        if not path:
            path = []
        self._check_value(path, value)
        head_result, head_payload = self.head.forwards(value=value[0], path=path)
        tail_result, tail_payload = self.tail.forwards(value=value[1:], path=path)

        if self.is_final():
            result_pair = None
        elif self.head.is_final():
            result_pair = tail_result
        elif self.tail.is_final():
            result_pair = head_result
        else:
            result_pair = [head_result, tail_result]

        return result_pair, [head_payload, tail_payload]

    def backwards(self, *, result, payload, path=None):
        if not path:
            path = []

        if self.is_final():
            result = [None, None]
        elif self.head.is_final():
            result = [None, result]
        elif self.tail.is_final():
            result = [result, None]

        if not isinstance(result, list):
            raise self._error(f"Not a list", path, result=result) from None
        if len(result) != 2:
            raise self._error(f"List is not of length 2", path, result=result) from None

        if not payload:
            payload = [None, None]

        return [
            self.head.backwards(result=result[0], payload=payload[0]),
            *self.tail.backwards(result=result[1], payload=payload[1]),
        ]

    def _check_value(self, path, value):
        if type(value) not in [list, tuple]:
            raise self._error(f"Not a list", path, value=value) from None
        if not len(value):
            raise self._error(f"List is empty", path, value=value) from None

    def to_funnel(self, *, value, path=None):
        if not path:
            path = []
        self._check_value(path, value)
        yield from self.head.to_funnel(path=path, value=value[0])
        yield from self.tail.to_funnel(path=path, value=value[1:])


@dataclass
class MatchOr(Node):
    branches: dict[str, Node]

    def is_final(self):
        return False

    def forwards(self, *, value, path=None):
        if not path:
            path = []
        last_error = None

        for k, b in self.branches.items():
            try:
                result, payload = b.forwards(
                    value=value,
                    path=path
                )
            except MatchError as e:
                last_error = e
            else:
                return {k: result}, {k: payload}
                #return result, payload

        raise self._error(
            "Or fail",
            path=path,
        ) from last_error

    def backwards(self, *, result, payload, path=None):
        if not path:
            path = []

        k = list(result.keys())[0]

        if not payload:
            payload = {k: None}
        try:
            branch = self.branches[k]
        except KeyError:
            raise self._error(
                "Branch not found",
                path=path,
                key=k
            )
        else:
            return branch.backwards(result=result[k], payload=payload[k])

    def to_funnel(self, *, value, path=None):
        if not path:
            path = []
        last_error = None

        for k, b in self.branches.items():
            try:
                yield from list(b.to_funnel(
                    value=value,
                    path=path
                ))
            except MatchError as e:
                last_error = e
            else:
                break
        else:
            raise self._error(
                "Or fail",
                path=path,
            ) from last_error


@dataclass
class MatchSigma(Node):
    """
    Represents a Dependent Pair (Sigma Type).
    1. Runs 'discriminator' on the input to get a Key.
    2. Uses Key to select a Schema from 'options'.
    3. Runs the selected Schema on the input.

    Mathematically: Σ(tag: Discriminator). Options(tag)
    """
    discriminator: Node
    options: dict[str, Node]

    def is_final(self):
        return all(o.is_final() for o in self.options.values())

    def forwards(self, *, value, path=None, context=None):
        # 1. Evaluate the Discriminator (The "Head" of the Pair)
        try:
            # We ignore the payload of the discriminator because it's just a
            # "read-only" calculation to determine control flow.
            tag_result, _ = self.discriminator.forwards(
                value=value,
                path=path,
                # context=context
            )
        except MatchError as e:
            raise self._error(f"Sigma discriminator failed", path) from e

        # 2. Select the Dependent Schema (The "Tail" Family)
        # We need the tag to be hashable (str/int) to look it up
        if tag_result not in self.options:
            raise self._error(
                f"Unknown Sigma tag: '{tag_result}'. Available: {list(self.options.keys())}",
                path,
                tag=tag_result
            )

        selected_node = self.options[tag_result]

        # 3. Execute the Selected Schema
        # We pass the ORIGINAL value down. The selected node captures the data.
        # (This is akin to "peeking" at the tag, then parsing the whole object)
        try:
            # We ignore the payload of the discriminator because it's just a
            # "read-only" calculation to determine control flow.
            result, inner_payload = selected_node.forwards(
                value=value,
                path=path,
                # context=context
            )
        except MatchError as e:
            raise self._error(f"Sigma application failed (discriminator: {tag_result})", path) from e

        # 4. Save State
        # We MUST store the tag in the payload to know which path to take backwards.
        return {"k": tag_result, "v": result}, inner_payload

    def backwards(self, *, result, payload, path=None, context=None):
        # 1. Retrieve the choice from Payload
        tag = payload.get("tag")
        inner_payload = payload.get("inner")

        if tag not in self.options:
            raise self._error(f"Invalid tag in payload: {tag}", path)

        # 2. Reconstruct using the specific schema
        selected_node = self.options[tag]

        return selected_node.backwards(
            result=result,
            payload=inner_payload,
            path=path,
            # context=context
        )

    def to_funnel(self, *, value, path=None):
        # 1. Try to determine the branch
        tag_result, _ = self.discriminator.forwards(value=value, path=path)
        if tag_result not in self.options:
            raise self._error(f"Invalid tag in payload: {tag_result}", path)
        # 2. Funnel into the specific branch
        try:
            yield from self.options[tag_result].to_funnel(value=value, path=path)
        except MatchError as e:
            raise self._error(f"Sigma application failed (discriminator: {tag_result})", path) from e


@dataclass
class MatchUnion(Node):
    """
    Untagged Union. Tries branches in order.
    Returns the raw result of the first matching branch.
    The Payload stores which branch was selected.
    """
    branches: dict[str, Node]

    def is_final(self):
        return False

    def forwards(self, *, value, path=None):
        if not path:
            path = []
        last_error = None

        for k, b in self.branches.items():
            try:
                result, inner_payload = b.forwards(
                    value=value,
                    path=path
                )
            except MatchError as e:
                last_error = e
            else:
                # CRITICAL DIFFERENCE:
                # We return 'result' directly (no wrapper).
                # We store 'k' (the branch name) in the Payload.
                return result, {"branch": k, "payload": inner_payload}

        raise self._error(
            "Union fail: No branches matched",
            path=path,
        ) from last_error

    def backwards(self, *, result, payload, path=None):
        if not path:
            path = []

        # 1. We MUST rely on the payload to know which branch we came from.
        # Unlike MatchOr, the 'result' doesn't contain the key.
        if not payload or "branch" not in payload:
            # Fallback logic could go here (e.g. try to detect branch from result),
            # but strictly speaking, a missing payload in a Union is a broken Lens.
            raise self._error("Missing payload for Union reconstruction", path)

        k = payload["branch"]
        inner_payload = payload["payload"]

        try:
            branch = self.branches[k]
        except KeyError:
            raise self._error(
                "Union branch from payload not found",
                path=path,
                key=k
            )

        # 2. Delegate to the specific branch
        return branch.backwards(
            result=result,
            payload=inner_payload,
            path=path
        )

    def to_funnel(self, *, value, path=None):
        if not path:
            path = []
        last_error = None

        for k, b in self.branches.items():
            try:
                yield from b.to_funnel(value=value, path=path)
            except MatchError as e:
                last_error = e
            else:
                # If a branch matches, we usually stop probing siblings
                # in a union, unless we want to find ambiguous overlaps.
                # Stopping on first match is consistent with forwards().
                return

        raise self._error(
            "Union fail: No branches matched",
            path=path,
        ) from last_error



@dataclass
class MatchBy(Node):
    discriminator: Node
    branches: dict[str, Node]
    rest: Node

    def is_final(self):
        return False

    def forwards(self, *, value, path=None):
        if not path:
            path = []
        last_error = None

        for k, b in self.branches.items():
            try:
                result, payload = b.forwards(
                    value=value,
                    path=path
                )
            except MatchError as e:
                last_error = e
            else:
                return {k: result}, {k: payload}

        raise self._error(
            "Or fail",
            path=path,
        ) from last_error

    def backwards(self, *, result, payload, path=None):
        if not path:
            path = []

        k = list(result.keys())[0]

        if not payload:
            payload = {k: None}
        try:
            branch = self.branches[k]
        except KeyError:
            raise self._error(
                "Branch not found",
                path=path,
                key=k
            )
        else:
            return branch.backwards(result=result[k], payload=payload[k])

    def to_funnel(self, *, value, path=None):
        if not path:
            path = []
        last_error = None

        for k, b in self.branches.items():
            try:
                yield from b.to_funnel(
                    value=value,
                    path=path
                )
            except MatchError as e:
                last_error = e

        raise self._error(
            "Or fail",
            path=path,
        ) from last_error


def to_dict(dcls: Any) -> Any:
    if dataclasses.is_dataclass(dcls.__class__):
        r = {k: to_dict(v) for k, v in dcls.__dict__.items()}
        r["type"] = dcls.__class__.__name__
        return r
    elif isinstance(dcls, list):
        return [to_dict(x) for x in dcls]
    elif isinstance(dcls, dict):
        return {k: to_dict(v) for k, v in dcls.items()}
    else:
        return dcls


@dataclass
class MatchIso(Node):
    """
    Bi-directional transformation adapter.

    Modes:
    1. Registry Mode: Provide `iso_name`. Functions are looked up globally.
    2. Manual Mode: Provide `forwards_fn` and `backwards_fn`.
    """
    inner: Node
    # Mode 1
    iso_name: ty.Optional[str] = None
    # Mode 2
    forwards_fn: ty.Optional[ty.Callable[[Any], Any]] = None
    backwards_fn: ty.Optional[ty.Callable[[Any], Any]] = None

    def __post_init__(self):
        # Enforce "Either/Or" logic
        has_name = self.iso_name is not None
        has_funcs = self.forwards_fn is not None and self.backwards_fn is not None

        if has_name and has_funcs:
            raise ValueError("Ambiguous MatchIso: Provide 'iso_name' OR functions, not both.")

        if not has_name and not has_funcs:
            raise ValueError("Invalid MatchIso: Must provide 'iso_name' OR (forwards_fn + backwards_fn).")

        # Validation for Manual Mode partials
        if not has_name and (self.forwards_fn is None or self.backwards_fn is None):
            raise ValueError("Manual MatchIso requires BOTH forwards_fn and backwards_fn.")

    def _get_logic(self):
        """Helper to resolve the logic source."""
        if self.iso_name:
            # Returns tuple (decoder, encoder) from registry
            return IsoRegistry.get(self.iso_name)
        else:
            return self.forwards_fn, self.backwards_fn

    def is_final(self):
        return self.inner.is_final()

    def forwards(self, *, value, path=None, context=None):
        # 1. Resolve Logic
        fwd, _ = self._get_logic()

        # 2. Execute
        try:
            outer_result = fwd(value)
        except Exception as e:
            source = f"'{self.iso_name}'" if self.iso_name else "custom function"
            raise self._error(
                f"Iso {source} forwards failed: {e}",
                path,
                value=value
            ) from e

        # 3. Run Inner
        inner_result, payload = self.inner.forwards(
            value=outer_result, path=path  #, context=context
        )

        return inner_result, payload

    def backwards(self, *, result, payload, path=None, context=None):
        _, bwd = self._get_logic()

        # 1. Run Inner Node Backwards FIRST
        # We need to recover the "Inner Input" (e.g. the Dict)
        inner_value = self.inner.backwards(
            result=result,
            payload=payload,
            path=path,
            # context=context
        )

        # 2. Apply Inverse Transformation LAST (to get Raw Input)
        try:
            raw_value = bwd(inner_value)
        except Exception as e:
            source = f"'{self.iso_name}'" if self.iso_name else "custom function"
            raise self._error(
                f"Iso {source} output restore failed: {e}",
                path,
                result=result
            ) from e

        return raw_value

    def to_funnel(self, *, value, path=None):
        # 1. Resolve Logic
        fwd, _ = self._get_logic()
        yield from self.inner.to_funnel(value=fwd(value), path=path)

    def to_ui_schema(self, *, value=None, path=None):
        schema = {
            "type": "MatchIso",
            "inner": self.inner.to_ui_schema(value=value, path=path)
        }

        if self.iso_name:
            # Good: The UI knows what this is (e.g. "snake_to_camel")
            schema["iso_name"] = self.iso_name
        else:
            # Fallback: The UI knows logic exists, but can't describe it easily
            # It might show "Custom Logic: <function ...>" as a read-only label
            schema["iso_name"] = None
            schema["custom_repr"] = f"Fwd: {self.forwards_fn.__name__} / Bwd: {self.backwards_fn.__name__}"

        return schema


# A simple global registry for this stage.
# In a production version, this would be a Context object passed in forwards/backwards.
SCHEMA_REGISTRY = {}

@dataclass
class MatchRec(Node):
    """
    Defines a Recursive Type (μ).
    Registers the 'body' node under 'name' so MatchRef can find it.
    """
    name: str
    body: Node

    def __post_init__(self):
        # Register immediately.
        # Warning: This is global state (side effect).
        # For a pure version, pass 'context' dict in forwards/backwards.
        SCHEMA_REGISTRY[self.name] = self.body

    def is_final(self):
        return self.body.is_final()

    def forwards(self, *, value, path=None):
        # Pass-through to the body
        return self.body.forwards(value=value, path=path)

    def backwards(self, *, result, payload, path=None):
        return self.body.backwards(result=result, payload=payload, path=path)

    def to_funnel(self, *, value, path=None):
        yield from self.body.to_funnel(value=value, path=path)


@dataclass
class MatchDefs(Node):
    """
    Registers a dictionary of nodes into the Global Registry.
    Useful for defining reusable types ("Diamond" dependencies).

    Usage:
        MatchDefs(
            defs={
                "User": MatchObjectFull(...),
                "Address": MatchObjectFull(...)
            },
            inner=MatchObjectFull({
                "buyer": MatchRef("User"),
                "seller": MatchRef("User")
            })
        )
    """
    defs: dict[str, Node]
    mask: dict[str, ty.Callable]
    inner: Node

    def __post_init__(self):
        # Eagerly register all definitions globally.
        # This allows MatchRef to find them immediately.

        def no_fn(*a, **kw):
            raise NotImplementedError()

        defs = dict(self.defs)
        if self.mask:
            for k, v in defs.items():
                if f := self.mask.get(k):
                    defs[k] = MatchPre(v, MatchIso(forwards_fn=f, backwards_fn=no_fn, inner=MatchAny()))
        SCHEMA_REGISTRY.update(defs)

    def is_final(self):
        return self.inner.is_final()

    def forwards(self, *, value, path=None):
        # Pass-through to the body
        return self.inner.forwards(value=value, path=path)

    def backwards(self, *, result, payload, path=None):
        return self.inner.backwards(result=result, payload=payload, path=path)

    def to_funnel(self, *, value, path=None):
        yield from self.inner.to_funnel(value=value, path=path)

    def to_ui_schema(self, *, value=None, path=None):
        # We export the definitions so the UI can render them (e.g. as a sidebar or hidden container)
        return {
            "type": "MatchDefs",
            "definitions": {
                k: v.to_ui_schema(value=None, path=path)
                for k, v in self.defs.items()
            },
            "inner": self.inner.to_ui_schema(value=value, path=path)
        }


@dataclass
class MatchRef(Node):
    """
    Refers to a type by name.
    Delays resolution until execution time (Late Binding).
    """
    ref_name: str

    def _get_node(self, path):
        try:
            return SCHEMA_REGISTRY[self.ref_name]
        except KeyError:
            raise self._error(f"Recursive reference '{self.ref_name}' not found", path)

    def is_final(self):
        # We assume False to avoid infinite recursion during checks,
        # or we need to check the registry. Safest is False.
        return False

    def forwards(self, *, value, path=None):
        node = self._get_node(path)
        return node.forwards(value=value, path=path)

    def backwards(self, *, result, payload, path=None):
        # NOTE: This relies on the registry being populated!
        node = self._get_node(path)
        return node.backwards(result=result, payload=payload, path=path)

    def to_funnel(self, *, value, path=None):
        node = self._get_node(path)
        yield from node.to_funnel(value=value, path=path)


@dataclass
class MatchPyTemplate(Node):
    """
    Parses a Python code string as a template.
    Replaces occurrences of 'XXX' (as a Name node) with the 'hole' schema.

    Usage:
        MatchPyTemplate("a = XXX", hole=MatchNumberAny())
        matches -> "a = 1", "a = 100"
    """
    template: str
    hole: Node = field(default_factory=MatchAny)
    hole_marker: str = "XXX"
    _compiled: Node = None

    def __post_init__(self):
        # 1. Parse the template string
        # We try to parse as module first, but if it's a snippet, we might need logic
        # to extract the statement. For simplicity, we parse as Module.
        try:
            cst_tree = libcst.parse_module(self.template)
        except Exception:
            # Fallback for expressions?
            raise ValueError(f"Could not parse template: {self.template}")

        # 2. Serialize to your JSON-AST format
        json_tree = serialize_dc(cst_tree)

        # 3. Compile into a Matcher Tree
        self._compiled = self._build_matcher(json_tree)

    def _build_matcher(self, data):
        """
        Recursively transforms the JSON-AST data into a Matcher Node tree.
        """

        # --- 1. Detect the Hole ---
        # LibCST parses "XXX" as a Name node: {"type": "Name", "value": "XXX", ...}
        # If we see this specific structure, we replace the WHOLE node with the hole schema.
        if isinstance(data, dict) and data.get("type") == "Name" and data.get("value") == self.hole_marker:
            return self.hole

        # --- 2. Handle Objects (CST Nodes) ---
        if isinstance(data, dict):
            # We construct a strict object matcher
            field_map = {}
            for k, v in data.items():
                field_map[k] = self._build_matcher(v)

            # We assume the "type" field must match exactly (e.g. "Assign", "Call")
            # If your serialize_dc adds 'type', we match it.
            if "type" in data:
                field_map["type"] = MatchExact(data["type"])

            return MatchObjectFull(field_map)

        # --- 3. Handle Lists (Body blocks, arguments) ---
        if isinstance(data, list):
            # Since this is a template, the list structure is rigid.
            # We use MatchCons to match [A, B, C] exactly.
            node = MatchNil()
            # Build linked list from end to start
            for item in reversed(data):
                node = MatchCons(head=self._build_matcher(item), tail=node)
            return node

        # --- 4. Primitives (Strings, Ints, None) ---
        # These must match exactly (e.g. variable names that aren't XXX, operator types)
        return MatchExact(data)

    # --- Delegate Standard Methods ---

    def is_final(self):
        return self._compiled.is_final()

    def forwards(self, *, value, path=None, context=None):
        return self._compiled.forwards(value=value, path=path) #, context=context)

    def backwards(self, *, result, payload, path=None, context=None):
        return self._compiled.backwards(result=result, payload=payload, path=path) #, context=context)

    def to_funnel(self, *, value, path=None):
        yield from self._compiled.to_funnel(value=value, path=path)


@dataclass
class MatchPre(Node):
    in_: Node
    out: Node

    def is_final(self):
        return False  # TODO

    def forwards(self, *, value, path=None, context=None):
        in_result, in_payload = self.in_.forwards(value=value, path=path)
        result, out_payload = self.out.forwards(
            value=in_result,
            path=path
        )
        return result, {"in": in_payload, "out": out_payload}

    def backwards(self, *, result, payload, path=None, context=None):
        # 1. Unpack payloads
        in_payload = payload["in"]
        out_payload = payload["out"]

        # 2. Reverse "Output" (Result -> Middle)
        mid_value = self.out.backwards(
            result=result,
            payload=out_payload,
            path=path,
            context=context
        )

        # 3. Reverse "Input" (Middle -> Raw Input)
        raw_value = self.in_.backwards(
            result=mid_value,
            payload=in_payload,
            path=path,
            context=context
        )

        return raw_value

    def to_funnel(self, *, value, path=None):
        in_result, in_payload = self.in_.forwards(value=value, path=path)
        yield from self.out.to_funnel(
            value=in_result,
            path=path
        )


def main():
    g = MatchObjectFull({"x": MatchAny(), "w": MatchNone()})
    print(to_dict(g))
    value = {"x": 1, "w": " "}
    r, p = g.forwards(value=value)
    print("r", r)
    print("p", p)
    v = g.backwards(result=r, payload=p)
    print("v", v)
    assert v == value