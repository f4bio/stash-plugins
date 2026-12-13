"""Exercise the production inventory and bulk entry point without a live Stash."""

import ast
import re
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest


PLUGIN = Path(__file__).resolve().parents[1] / "renamerOnUpdate.py"
FALLBACKS = {
    "studio_templates": {"Studio": "$title"},
    "p_studio_templates": {"Studio": "/staging"},
    "p_path_templates": {"/source": "/staging"},
    "use_default_template": True,
    "p_use_default_template": True,
    "p_non_organized": "/incoming",
}


class PluginExit(Exception):
    pass


@pytest.fixture
def plugin():
    tree = ast.parse(PLUGIN.read_text(encoding="utf-8"))
    functions = {"graphql_bulk_route_tag_ids", "graphql_findScene"}
    definitions = [
        node for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name in functions
    ]
    bulk = next(
        node for node in reversed(tree.body)
        if isinstance(node, ast.If) and isinstance(node.test, ast.Name)
        and node.test.id == "PLUGIN_ARGS"
    )
    configuration = SimpleNamespace(
        **dict.fromkeys(FALLBACKS, None),
        tag_templates={"A_B": "$title", "both": "$date"},
        p_tag_templates={"both": "/staging", "move (A+B)": "/archive"},
        batch_number_scene=2,
    )
    environment = {
        "re": re,
        "config": configuration,
        "FILE_QUERY": "",
        "PLUGIN_ARGS": "bulk",
        "callGraphQL": Mock(),
        "exit_plugin": Mock(side_effect=PluginExit),
        "connect_db": Mock(),
        "log": Mock(),
    }
    exec(compile(ast.Module(body=definitions, type_ignores=[]), str(PLUGIN), "exec"), environment)
    return environment, compile(ast.Module(body=[bulk], type_ignores=[]), str(PLUGIN), "exec")


def test_tag_only_query_uses_both_template_sets_and_exact_names(plugin):
    env, _ = plugin
    result = {"count": 2, "scenes": [{"id": "41"}, {"id": "42"}]}
    env["callGraphQL"].side_effect = [
        {"findTags": {"tags": [
            {"id": "1", "name": "AXB"},
            {"id": "2", "name": "a_b"},
            {"id": "3", "name": "A_B"},
            {"id": "4", "name": "both"},
            {"id": "5", "name": "move (A+B)"},
        ]}},
        {"findScenes": result},
    ]

    assert env["graphql_findScene"](2, "ASC") == result
    tag_call, scene_call = env["callGraphQL"].call_args_list
    tag_query, tag_variables = tag_call.args
    assert "MATCHES_REGEX" in tag_query
    pattern = tag_variables["pattern"]
    assert all(re.fullmatch(pattern, name) for name in ("A_B", "both", "move (A+B)"))
    assert not any(re.fullmatch(pattern, name) for name in ("AXB", "a_b", "move AB", "both extra"))
    scene_query, scene_variables = scene_call.args
    assert "scene_filter: $scene_filter" in scene_query
    assert scene_variables == {
        "filter": {"direction": "ASC", "page": 1, "per_page": 2, "sort": "updated_at"},
        "scene_filter": {"tags": {"value": ["3", "4", "5"], "modifier": "INCLUDES", "depth": 0}},
    }


@pytest.mark.parametrize("flag,value", FALLBACKS.items())
def test_non_tag_route_keeps_unfiltered_inventory(plugin, flag, value):
    env, _ = plugin
    setattr(env["config"], flag, value)
    env["callGraphQL"].return_value = {"findScenes": {"count": 1, "scenes": [{"id": "10"}]}}
    assert env["graphql_findScene"](-1, "ASC")["count"] == 1
    env["callGraphQL"].assert_called_once()
    assert "scene_filter" not in env["callGraphQL"].call_args.args[1]


@pytest.mark.parametrize("configured", [False, True])
def test_no_route_ids_finishes_without_a_scene_query_or_database(plugin, configured):
    env, bulk = plugin
    if not configured:
        env["config"].tag_templates = {}
        env["config"].p_tag_templates = {}
    env["callGraphQL"].return_value = {"findTags": {"tags": []}}
    with pytest.raises(PluginExit):
        exec(bulk, env)
    assert env["callGraphQL"].call_count == int(configured)
    env["exit_plugin"].assert_called_once_with("No scenes to rename.")
    env["connect_db"].assert_not_called()


def test_empty_filtered_inventory_finishes_before_opening_database(plugin):
    env, bulk = plugin
    env["callGraphQL"].side_effect = [
        {"findTags": {"tags": [{"id": "3", "name": "A_B"}]}},
        {"findScenes": {"count": 0, "scenes": []}},
    ]
    with pytest.raises(PluginExit):
        exec(bulk, env)
    env["exit_plugin"].assert_called_once_with("No scenes to rename.")
    env["connect_db"].assert_not_called()


def test_lookup_error_is_visible_instead_of_an_empty_success(plugin):
    env, bulk = plugin
    env["callGraphQL"].return_value = None
    with pytest.raises(PluginExit):
        exec(bulk, env)
    env["exit_plugin"].assert_called_once_with(err="Could not resolve bulk rename routing tags.")
    env["callGraphQL"].assert_called_once()
    env["connect_db"].assert_not_called()
