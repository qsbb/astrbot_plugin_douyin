"""Use the actual kernel consumer from a separately supplied local source tree.

NX_KERNEL_SOURCE must identify the kernel checkout, not a live plugin host.
This integration starts no browser, device, network service or model.
"""

import asyncio
import os
from pathlib import Path
from types import SimpleNamespace

import pytest
from astrbot_plugin_douyin.core.models import PLUGIN_ID, PLUGIN_NAME, SERIES_ID
from astrbot_plugin_douyin.main import DouyinPlugin
from astrbot_plugin_douyin.series_diagnostics import DiagnosticBuffer


def test_module_declares_existing_standalone_and_read_only_surface():
    instance = object.__new__(DouyinPlugin)
    declaration = instance.series_module_contract()
    web = instance.webui_panels_contract()
    assert declaration["plugin_id"] == PLUGIN_ID
    assert declaration["series_id"] == SERIES_ID
    assert declaration["display_name"] == PLUGIN_NAME
    assert declaration["version"] == "1.0"
    assert declaration["standalone"]["available"] is True
    assert (Path(__file__).parents[1] / "pages/manager/index.html").is_file()
    assert declaration["panels"] == ["status"]
    assert set(declaration["capabilities"]) == {"diagnostics", "webui"}
    assert web["version"] == "1.0"
    assert web["managed"]["level"] == "read"
    assert not instance.webui_panel_action("status", "unknown")["success"]


@pytest.mark.asyncio
async def test_actual_kernel_discovers_reads_and_clears_diagnostics(monkeypatch):
    kernel = os.environ.get("NX_KERNEL_SOURCE")
    if not kernel:
        pytest.skip("set NX_KERNEL_SOURCE to the offline kernel checkout")
    kernel_path = await asyncio.to_thread(Path(kernel).resolve)
    assert kernel_path.name == "astrbot_plugin_update_manager"
    assert await asyncio.to_thread((kernel_path / "pages_api.py").is_file)
    monkeypatch.syspath_prepend(str(kernel_path.parent))
    from astrbot_plugin_update_manager.core.trusted import TRUSTED_BY_ID
    from astrbot_plugin_update_manager.pages_api import PagesAPIMixin

    producer = object.__new__(DouyinPlugin)
    producer.diagnostics = DiagnosticBuffer()
    producer.diagnostics.emit("INFO", "TEST_EVENT", "Synthetic diagnostic")
    snapshot = SimpleNamespace(
        name=PLUGIN_ID,
        loaded=True,
        display_name=PLUGIN_NAME,
        repo=f"https://github.com/qsbb/{PLUGIN_ID}",
    )
    consumer = PagesAPIMixin()
    consumer.adapter = SimpleNamespace(
        snapshot_plugins=lambda: _snapshots(snapshot),
        get_plugin_instance=lambda plugin_id: (
            producer if plugin_id == PLUGIN_ID else None
        ),
    )
    providers = await consumer._diagnostic_providers()
    found = [p for p in providers if p.plugin_id == PLUGIN_ID]
    assert len(found) == 1 and found[0].self_declared
    assert PLUGIN_ID not in TRUSTED_BY_ID  # no lifecycle promotion
    member, events = await consumer._read_plugin_diagnostics(
        found[0], after_seq=0, limit=5
    )
    assert member["status"] == "ready"
    assert [event["code"] for event in events] == ["TEST_EVENT"]
    refused, code = await consumer._diagnostic_clear_core({"plugin_ids": [PLUGIN_ID]})
    assert code == 400 and refused["error"] == "CONFIRMATION_REQUIRED"
    cleared_result, code = await consumer._diagnostic_clear_core(
        {"confirm": True, "plugin_ids": [PLUGIN_ID]}
    )
    assert code == 200 and cleared_result["cleared"] == [PLUGIN_ID]
    member2, cleared = await consumer._read_plugin_diagnostics(
        found[0], after_seq=0, limit=5
    )
    assert member2["status"] == "ready" and cleared == []
    assert member2["stream_id"] != member["stream_id"]
    snapshot.repo = f"https://github.com/other/{PLUGIN_ID}"
    assert await consumer._discover_diagnostic_provider(snapshot) is None


async def _snapshots(snapshot):
    return [snapshot]
