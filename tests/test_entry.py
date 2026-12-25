import inspect
import json
import re
from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
import yaml
from astrbot_plugin_douyin import main
from astrbot_plugin_douyin.core.models import PLUGIN_ID, PLUGIN_NAME, PluginError
from astrbot_plugin_douyin.core.settings import Settings
from astrbot_plugin_douyin.tools import caller_from_event

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def plugin(tmp_path, monkeypatch):
    monkeypatch.setattr(
        main.StarTools, "get_data_dir", lambda _: tmp_path / "host-data"
    )
    context = SimpleNamespace(
        unregister_llm_tool=Mock(),
        get_registered_star=Mock(return_value=None),
        register_web_api=Mock(),
    )
    return main.DouyinPlugin(context, {})


def test_metadata_is_only_version_source():
    metadata = yaml.safe_load((ROOT / "metadata.yaml").read_text(encoding="utf-8"))
    assert metadata["display_name"] == PLUGIN_NAME
    assert (
        ROOT.name
        == metadata["name"]
        == main.DouyinPlugin.registered_metadata[0]
        == PLUGIN_ID
    )
    assert (
        metadata["version"]
        == main.__version__
        == main.DouyinPlugin.registered_metadata[3]
    )


def test_schema_defaults_match_validated_settings():
    schema = json.loads((ROOT / "_conf_schema.json").read_text(encoding="utf-8"))
    assert set(schema) == set(asdict(Settings()))
    defaults = {key: item["default"] for key, item in schema.items()}
    assert Settings.from_mapping(defaults) == Settings()
    assert all(
        {"type", "default", "description"} <= set(item) for item in schema.values()
    )


@pytest.mark.parametrize(
    "config",
    [
        {"enabled": "false"},
        {"action_limit_per_hour": True},
        {"allowed_origins": [1]},
        {"allowed_actions": ["delete_account"]},
        {"browser_channel": "arbitrary executable"},
    ],
)
def test_invalid_settings_fail_closed(config):
    with pytest.raises(PluginError):
        Settings.from_mapping(config)


def test_all_tool_docstrings_supply_each_parameter():
    for name in main.TOOL_NAMES:
        method = getattr(main.DouyinPlugin, name)
        signature = inspect.signature(method)
        expected = set(signature.parameters) - {"self", "event"}
        actual = set(
            re.findall(
                r"^\s+(\w+)\((?:string|number|boolean|object|array)\):",
                inspect.getdoc(method),
                re.M,
            )
        )
        assert actual == expected, name
        assert method.tool_name == name


def test_management_commands_require_admin():
    for name in ("dy_status", "dy_login", "dy_pause", "dy_resume", "dy_receipts"):
        assert getattr(main.DouyinPlugin, name).required_role == "admin"


def test_identity_is_from_host_event():
    event = SimpleNamespace(
        unified_msg_origin="real-origin",
        get_sender_id=lambda: "real-owner",
        is_admin=lambda: True,
    )
    assert caller_from_event(event).actor_id == "real-owner"


def test_init_does_not_open_browser_or_write_install_dir(plugin, tmp_path):
    assert plugin.service.browser._page is None
    assert not (tmp_path / "host-data").exists()
    assert plugin.plugin_health()["status"] == "ok"
    assert plugin.diagnostic_log_contract()["storage"] == "memory_only"
    assert plugin.webui_panel_data("status")["success"]
    assert (
        plugin.webui_panel_action("status", "send", {"role": "owner"})["success"]
        is False
    )


async def test_terminate_cleans_service_and_only_owned_tools(plugin):
    plugin.service.close = AsyncMock()
    await plugin.terminate()
    plugin.service.close.assert_awaited_once()
    assert plugin.page_api.closed
    assert [
        call.args[0] for call in plugin.context.unregister_llm_tool.call_args_list
    ] == list(main.TOOL_NAMES)


def test_plugin_registers_page_api_without_starting_browser(plugin):
    assert plugin.page_api.registered
    assert plugin.context.register_web_api.call_count == 10
    assert all(
        call.args[0].startswith(f"/{PLUGIN_ID}/page/")
        for call in plugin.context.register_web_api.call_args_list
    )
    assert plugin.service.browser._page is None


async def test_host_initialize_starts_browser_preparation_in_background(plugin):
    plugin.browser_runtime.start = Mock()
    await plugin.initialize()
    plugin.browser_runtime.start.assert_called_once_with()


async def test_invalid_mentions_never_reach_executor(plugin):
    plugin.service.execute = AsyncMock()
    result = json.loads(
        await plugin.douyin_post_comment(
            None, "123456", "评论", "intent-0001", mentions_json="{"
        )
    )
    assert result["code"] == "INVALID_ARGUMENT"
    plugin.service.execute.assert_not_awaited()


@pytest.mark.asyncio
async def test_agent_read_views_are_compact_explicitly_expandable_and_keep_page_result(
    plugin,
):
    event = SimpleNamespace(
        unified_msg_origin="scope:FriendMessage:fake",
        get_sender_id=lambda: "fake",
        is_admin=lambda: True,
    )
    long_text = "未核验资料" * 800
    candidate = {
        "video_ref": "12345678901234567890",
        "canonical_url": "https://www.douyin.com/video/12345678901234567890",
        "title": long_text,
        "author": {"target_ref": "user:123", "nickname": "示例", "uid": "123"},
        "observation_kind": "played_sample",
        "evidence": [{"kind": "playback_sample", "playback_advanced": True}],
        "duration_ms": 1200,
        "liked": False,
    }
    original = {
        "schema_version": "douyin.result.v1",
        "request_id": "test-1234",
        "status": "ok",
        "code": "OK",
        "source_trust": "untrusted_platform_content",
        "data": {"videos": [candidate] * 10},
    }
    plugin.service.execute = AsyncMock(return_value=original)
    compact = json.loads(await plugin.douyin_search(event, "假数据", 10))
    assert len(compact["data"]["videos"][0]["title"]) < 4000
    assert compact["data"]["videos"][0]["video_ref"] == candidate["video_ref"]
    assert compact["data"]["videos"][0]["evidence"] == candidate["evidence"]
    assert compact["data"]["result_view"]["truncated_fields"] == 10
    assert compact["request_id"] == original["request_id"]
    assert len(original["data"]["videos"][0]["title"]) == len(long_text)
    full = json.loads(await plugin.douyin_search(event, "假数据", 10, detail="full"))
    assert full == original


@pytest.mark.asyncio
async def test_comment_compact_view_preserves_cursor_ids_and_explicit_truncation(
    plugin,
):
    event = SimpleNamespace(
        unified_msg_origin="scope:FriendMessage:fake",
        get_sender_id=lambda: "fake",
        is_admin=lambda: True,
    )
    item = {
        "comment_ref": "12345",
        "reply_to": "67890",
        "video_ref": "987654",
        "text": "评论" * 2000,
        "author": {"target_ref": "user:123", "nickname": "作者"},
        "mentions": [{"raw": "external"}],
    }
    original = {
        "schema_version": "douyin.result.v1",
        "request_id": "test-1234",
        "status": "ok",
        "code": "OK",
        "source_trust": "untrusted_platform_content",
        "data": {"comments": [item] * 50, "cursor": "local:abcdef", "has_more": True},
    }
    plugin.service.execute = AsyncMock(return_value=original)
    result = json.loads(await plugin.douyin_read_comments(event, "987654", 50))
    assert len(result["data"]["comments"]) == 50
    assert result["data"]["cursor"] == original["data"]["cursor"]
    assert result["data"]["has_more"] is True
    assert len(result["data"]["comments"][0]["text"]) < 4000
    for field in ("comment_ref", "reply_to", "video_ref"):
        assert result["data"]["comments"][0][field] == item[field]
    assert len(result["data"]["comments"][0]["author"]["target_ref"]) > 0
    assert len(json.dumps(result, ensure_ascii=False)) < 30000


@pytest.mark.asyncio
async def test_invalid_read_view_does_not_start_a_browser_operation(plugin):
    event = SimpleNamespace(
        unified_msg_origin="scope:FriendMessage:fake",
        get_sender_id=lambda: "fake",
        is_admin=lambda: True,
    )
    plugin.service.execute = AsyncMock()
    result = json.loads(await plugin.douyin_browse(event, detail="unknown"))
    assert result["code"] == "INVALID_ARGUMENT"
    plugin.service.execute.assert_not_awaited()
