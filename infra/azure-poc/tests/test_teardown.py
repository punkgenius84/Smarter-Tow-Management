"""Teardown deletes only a tagged PoC resource group, and only when explicitly confirmed."""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import teardown as td

SUB = "sub-1"
GROUP = "stm-poc-abc123-rg"
TAGS = {"stm-poc": "true", "data": "synthetic-only"}


class FakeAz:
    def __init__(self, *, exists=True, tags=TAGS, deleted_vaults=None):
        self.exists, self.tags = exists, tags
        self.deleted_vaults = deleted_vaults if deleted_vaults is not None else []
        self.calls = []

    def __call__(self, args):
        self.calls.append(list(args))
        verb = tuple(args[:2])
        if verb == ("group", "exists"):
            return "true\n" if self.exists else "false\n"
        if verb == ("group", "show"):
            return json.dumps({"name": GROUP, "tags": self.tags})
        if verb == ("resource", "list"):
            return json.dumps(
                [{"type": "Microsoft.KeyVault/vaults", "name": "stmpocabc123kv"}]
            )
        if verb == ("group", "delete"):
            self.exists = False
            # Deleted-vault records may not carry tags; teardown must not depend on them.
            self.deleted_vaults = [
                {
                    "name": "stmpocabc123kv",
                    "properties": {
                        "vaultId": f"/subscriptions/{SUB}/resourceGroups/{GROUP}/providers/Microsoft.KeyVault/vaults/stmpocabc123kv",
                    },
                }
            ]
            return ""
        if verb == ("keyvault", "list-deleted"):
            return json.dumps(self.deleted_vaults)
        if verb == ("keyvault", "purge"):
            self.deleted_vaults = []
            return ""
        raise AssertionError(f"unexpected {args}")

    def deleted(self):
        return any(c[:2] == ["group", "delete"] for c in self.calls)


def _go(fake, **kw):
    lines = []
    code = td.teardown(fake, SUB, kw.pop("group", GROUP), out=lines.append, **kw)
    return code, "\n".join(lines)


def test_dry_run_is_the_default_and_deletes_nothing():
    fake = FakeAz()
    code, out = _go(fake, execute=False, confirm=None)
    assert code == 0 and not fake.deleted()
    assert "Dry run" in out and "stmpocabc123kv" in out


def test_execute_needs_the_exact_group_name():
    fake = FakeAz()
    code, out = _go(fake, execute=True, confirm="stm-poc-abc123")
    assert code == 1 and not fake.deleted()
    assert "--confirm must repeat" in out


def test_refuses_a_group_without_the_poc_tags():
    fake = FakeAz(tags={"stm-poc": "true"})
    code, out = _go(fake, execute=True, confirm=GROUP)
    assert code == 1 and not fake.deleted()
    assert "lacks the PoC tags" in out


def test_refuses_names_that_are_not_poc_groups():
    for name in ("prod-rg", "stm-poc-rg", "stm-poc-abc123-rg-extra", "STM-POC-ABC-RG"):
        fake = FakeAz()
        code, _out = _go(fake, group=name, execute=True, confirm=name)
        assert code == 1 and not fake.calls, name


def test_confirmed_teardown_deletes_purges_and_verifies():
    fake = FakeAz()
    code, out = _go(fake, execute=True, confirm=GROUP)
    assert code == 0 and fake.deleted()
    assert any(c[:2] == ["keyvault", "purge"] for c in fake.calls)
    assert "Verified" in out


def test_verify_gone_reports_leftover_soft_deleted_vaults():
    fake = FakeAz(
        exists=False,
        deleted_vaults=[
            {
                "name": "stmpocabc123kv",
                "properties": {
                    "vaultId": f"/subscriptions/{SUB}/resourceGroups/{GROUP}/providers/Microsoft.KeyVault/vaults/stmpocabc123kv",
                    "tags": TAGS,
                },
            }
        ],
    )
    lines = []
    assert td.verify_gone(fake, SUB, GROUP, out=lines.append) == 1
    assert "still hold secrets" in "\n".join(lines)


def test_missing_group_is_nothing_to_do():
    fake = FakeAz(exists=False)
    code, _out = _go(fake, execute=True, confirm=GROUP)
    assert code == 0 and not fake.deleted()


def _deleted_vault(name, group=GROUP, tags=None, props=True):
    entry = {"name": name}
    if props:
        entry["properties"] = {
            "vaultId": f"/subscriptions/{SUB}/resourceGroups/{group}/providers/Microsoft.KeyVault/vaults/{name}",
        }
        if tags is not None:
            entry["properties"]["tags"] = tags
    return entry


def test_soft_deleted_vault_without_tags_is_still_found():
    fake = FakeAz(exists=False, deleted_vaults=[_deleted_vault("stmpocabc123kv")])
    lines = []
    assert td.verify_gone(fake, SUB, GROUP, out=lines.append) == 1
    assert "still hold secrets" in "\n".join(lines)


def test_vault_is_found_by_expected_name_even_without_a_vault_id():
    fake = FakeAz(
        exists=False, deleted_vaults=[_deleted_vault("stmpocabc123kv", props=False)]
    )
    assert td.verify_gone(fake, SUB, GROUP, out=lambda _: None) == 1


def test_other_groups_soft_deleted_vaults_are_not_counted_or_purged():
    other = _deleted_vault("prodvault", group="prod-rg", tags={"stm-poc": "true"})
    fake = FakeAz(exists=False, deleted_vaults=[other])
    assert td.verify_gone(fake, SUB, GROUP, out=lambda _: None) == 0
    assert not any(c[:2] == ["keyvault", "purge"] for c in fake.calls)


def test_unreadable_deleted_vault_list_is_not_confirmed():
    class Garbled(FakeAz):
        def __call__(self, args):
            if tuple(args[:2]) == ("keyvault", "list-deleted"):
                self.calls.append(list(args))
                return '{"unexpected": "shape"}'
            return super().__call__(args)

    lines = []
    assert td.verify_gone(Garbled(exists=False), SUB, GROUP, out=lines.append) == 1
    assert "NOT CONFIRMED" in "\n".join(lines)


def test_teardown_reports_unconfirmed_purge_instead_of_crashing():
    class GarbledAfterDelete(FakeAz):
        def __call__(self, args):
            if tuple(args[:2]) == ("keyvault", "list-deleted"):
                self.calls.append(list(args))
                return "not json"
            return super().__call__(args)

    fake = GarbledAfterDelete()
    lines = []
    code = td.teardown(fake, SUB, GROUP, execute=True, confirm=GROUP, out=lines.append)
    assert code == 1 and fake.deleted()
    assert "NOT CONFIRMED" in "\n".join(lines)
