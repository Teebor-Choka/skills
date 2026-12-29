"""Tests for cost.py: dollars from cost-state segments and from deduped per-message usage."""
import json

import pytest

from helpers import asst_text, asst_tool, at, load, tool_result, write

cost = load("cost.py")

PRICES = {"claude-sonnet": {"in": 3.0, "out": 15.0, "cache_write": 3.75, "cache_read": 0.30}}
MODEL = "claude-sonnet-4-5"


def usage(inp=0, out=0, cw=0, cr=0):
    return {"input_tokens": inp, "output_tokens": out,
            "cache_creation_input_tokens": cw, "cache_read_input_tokens": cr}


def msg(msg_id, u, model=MODEL, ts="2026-03-04T10:00:00Z"):
    return at(asst_text("x", msg_id=msg_id, model=model, usage=u), ts)


def test_usage_is_priced_per_token_class(tmp_path):
    rows = [msg("m1", usage(1_000_000, 1_000_000, 1_000_000, 1_000_000))]
    r = cost.cost_of([write(tmp_path, rows)], prices=PRICES)
    assert r["usage_usd"] == pytest.approx(3.0 + 15.0 + 3.75 + 0.30)


def test_a_message_logged_once_per_content_block_is_priced_once(tmp_path):
    rows = [msg("m1", usage(1_000_000)), msg("m1", usage(1_000_000)), msg("m1", usage(1_000_000))]
    r = cost.cost_of([write(tmp_path, rows)], prices=PRICES)
    assert r["usage_usd"] == pytest.approx(3.0)
    assert r["messages"] == 1


def test_a_continuation_that_repeats_a_message_does_not_double_count(tmp_path):
    a = write(tmp_path, [msg("m1", usage(1_000_000))], name="a.jsonl")
    b = write(tmp_path, [msg("m1", usage(1_000_000)), msg("m2", usage(1_000_000))], name="b.jsonl")
    assert cost.cost_of([a, b], prices=PRICES)["usage_usd"] == pytest.approx(6.0)


def test_unknown_model_warns_and_costs_nothing(tmp_path):
    rows = [msg("m1", usage(1_000_000), model="mystery-model-9")]
    r = cost.cost_of([write(tmp_path, rows)], prices=PRICES)
    assert r["usage_usd"] == 0
    assert any("mystery-model-9" in w for w in r["warnings"])


def test_default_price_table_knows_the_three_model_families(tmp_path):
    for fam in ("claude-opus-4-5", "claude-sonnet-4-5", "claude-haiku-4-5"):
        r = cost.cost_of([write(tmp_path, [msg("m", usage(1000), model=fam)], name=fam + ".jsonl")])
        assert r["warnings"] == [] and r["usage_usd"] > 0


def test_cost_state_sums_segments_across_resets(tmp_path):
    rows = [{"type": "cost-state", "totalCostUsd": v} for v in (1.0, 2.5, 0.5, 1.2)]
    r = cost.cost_of([write(tmp_path, rows)], prices=PRICES)
    assert r["cost_state_usd"] == pytest.approx(3.7)  # 2.5 before the reset + 1.2 after


def test_no_cost_state_reports_none_not_zero(tmp_path):
    r = cost.cost_of([write(tmp_path, [msg("m1", usage(10))])], prices=PRICES)
    assert r["cost_state_usd"] is None


def test_window_applies_to_usage_by_event_time(tmp_path):
    rows = [msg("old", usage(1_000_000), ts="2026-01-01T00:00:00Z"),
            msg("new", usage(1_000_000), ts="2026-03-04T00:00:00Z")]
    r = cost.cost_of([write(tmp_path, rows)], prices=PRICES, since="2026-02-01")
    assert r["usage_usd"] == pytest.approx(3.0)


def test_cli_prints_both_figures_as_json(tmp_path, capsys):
    write(tmp_path, [msg("m1", usage(1_000_000))])
    assert cost.main([str(tmp_path)]) == 0
    out = json.loads(capsys.readouterr().out)
    assert {"usage_usd", "cost_state_usd", "warnings", "by_model"} <= set(out)


def test_cost_state_key_spelled_totalCostUSD_is_read(tmp_path):
    rows = [{"type": "cost-state", "totalCostUSD": v} for v in (1.0, 2.5)]
    assert cost.cost_of([write(tmp_path, rows)], prices=PRICES)["cost_state_usd"] == pytest.approx(2.5)


# --- --top N: the most expensive single requests -------------------------------


def req(msg_id, u, tool=None, use_id=None, ts="2026-03-04T10:00:00Z"):
    row = asst_tool(tool, {}, msg_id=msg_id, use_id=use_id, model=MODEL, usage=u) if tool \
        else asst_text("x", msg_id=msg_id, model=MODEL, usage=u)
    return at(row, ts)


def test_top_ranks_requests_by_usd_and_caps_at_n(tmp_path):
    rows = [req("a", usage(1_000_000)), req("b", usage(3_000_000)), req("c", usage(2_000_000))]
    r = cost.cost_of([write(tmp_path, rows)], prices=PRICES, top=2)
    assert [t["message_id"] for t in r["top"]] == ["b", "c"]
    assert r["top"][0]["usd"] == pytest.approx(9.0)


def test_top_is_absent_unless_asked(tmp_path):
    r = cost.cost_of([write(tmp_path, [req("a", usage(10))])], prices=PRICES)
    assert "top" not in r


def test_top_names_the_tool_result_that_came_right_before_the_request(tmp_path):
    rows = [req("a", usage(10), tool="Read", use_id="t1"),
            at(tool_result("file body", use_id="t1"), "2026-03-04T10:00:01Z"),
            req("b", usage(1_000_000))]
    top = cost.cost_of([write(tmp_path, rows)], prices=PRICES, top=5)["top"]
    by_id = {t["message_id"]: t for t in top}
    assert by_id["b"]["after_tool"] == "Read"
    assert by_id["a"]["after_tool"] is None  # follows a human turn, not a tool result


def test_top_after_tool_resets_once_the_next_request_has_started(tmp_path):
    rows = [req("a", usage(10), tool="Bash", use_id="t1"), tool_result("out", use_id="t1"),
            req("b", usage(10)), req("c", usage(10))]
    by_id = {t["message_id"]: t for t in
             cost.cost_of([write(tmp_path, rows)], prices=PRICES, top=5)["top"]}
    assert by_id["b"]["after_tool"] == "Bash" and by_id["c"]["after_tool"] is None


def test_top_row_anchors_to_file_and_line_and_carries_tokens(tmp_path):
    p = write(tmp_path, [req("a", usage(5, 7, 11, 13))])
    row = cost.cost_of([p], prices=PRICES, top=1)["top"][0]
    assert row["path"] == p and row["line"] == 1 and row["model"] == MODEL
    assert (row["input_tokens"], row["output_tokens"]) == (5, 7)
    assert (row["cache_creation_input_tokens"], row["cache_read_input_tokens"]) == (11, 13)


def test_top_skips_unpriced_models_and_says_so(tmp_path):
    rows = [req("a", usage(1_000_000))]
    rows[0]["message"]["model"] = "mystery-model-9"
    r = cost.cost_of([write(tmp_path, rows)], prices=PRICES, top=3)
    assert r["top"] == [] and r["warnings"]


def test_cli_top_flag_prints_the_ranking(tmp_path, capsys):
    write(tmp_path, [req("a", usage(1_000_000))])
    assert cost.main([str(tmp_path), "--top", "1"]) == 0
    assert json.loads(capsys.readouterr().out)["top"][0]["message_id"] == "a"


def test_top_after_tool_is_cleared_by_any_assistant_entry_between(tmp_path):
    rows = [req("m1", usage(10), tool="Read", use_id="t1"), tool_result("x", use_id="t1"),
            req("m1", usage(10)), req("m2", usage(10))]
    by_id = {t["message_id"]: t for t in
             cost.cost_of([write(tmp_path, rows)], prices=PRICES, top=5)["top"]}
    assert by_id["m2"]["after_tool"] is None


def test_top_tool_names_do_not_leak_across_files(tmp_path):
    a = write(tmp_path, [req("m1", usage(10), tool="Grep", use_id="t1")], name="a.jsonl")
    b = write(tmp_path, [tool_result("x", use_id="t1"), req("m2", usage(10))], name="b.jsonl")
    by_id = {t["message_id"]: t for t in cost.cost_of([a, b], prices=PRICES, top=5)["top"]}
    assert by_id["m2"]["after_tool"] is None


# --- the default price table: list prices of the 5.x models, 5m and 1h cache writes ----------


def split_usage(inp=0, out=0, cw5m=0, cw1h=0, cr=0):
    return {"input_tokens": inp, "output_tokens": out, "cache_read_input_tokens": cr,
            "cache_creation_input_tokens": cw5m + cw1h,
            "cache_creation": {"ephemeral_5m_input_tokens": cw5m, "ephemeral_1h_input_tokens": cw1h}}


def usd_of(model, u, tmp_path):
    tmp_path.mkdir(exist_ok=True)
    rows = [at(asst_text("x", msg_id="m", model=model, usage=u), "2026-03-04T10:00:00Z")]
    r = cost.cost_of([write(tmp_path, rows)])
    assert r["warnings"] == []
    return r["usage_usd"]


M = 1_000_000


@pytest.mark.parametrize("model, expected", [
    ("claude-sonnet-5-5", 2 + 10 + 0.10 + 2.5 + 4),
    ("claude-sonnet-5-6", 2 + 10 + 0.10 + 2.5 + 4),
    ("claude-sonnet-5", 2 + 10 + 0.20 + 2.5 + 4),
    ("claude-opus-5-5", 4 + 20 + 0.20 + 5 + 8),
    ("claude-opus-5", 5 + 25 + 0.50 + 6.25 + 10),
    ("claude-haiku-5-5", 0.50 + 2.50 + 0.05 + 0.625 + 1.0),  # prompt over 100k: higher prices
    ("claude-haiku-4-5-20251001", 1 + 5 + 0.10 + 1.25 + 2),
])
def test_default_prices_match_the_published_list_per_token_class(model, expected, tmp_path):
    u = split_usage(M, M, M, M, M)
    assert usd_of(model, u, tmp_path) == pytest.approx(expected)


def test_one_hour_cache_writes_cost_more_than_five_minute_ones(tmp_path):
    five = usd_of("claude-sonnet-5-5", split_usage(cw5m=M), tmp_path)
    hour = usd_of("claude-sonnet-5-5", split_usage(cw1h=M), tmp_path / "h")
    assert (five, hour) == (pytest.approx(2.5), pytest.approx(4.0))


def test_a_transcript_without_the_cache_split_prices_every_write_as_five_minute(tmp_path):
    assert usd_of("claude-sonnet-5-5", usage(cw=M), tmp_path) == pytest.approx(2.5)


def test_haiku_55_pays_the_higher_prices_when_the_whole_prompt_is_over_100k(tmp_path):
    # the prompt counts input, cache writes and cache reads together
    u = split_usage(inp=1000, out=M, cr=100_000)
    assert usd_of("claude-haiku-5-5", u, tmp_path) == pytest.approx(
        1000 * 0.50 / M + 2.50 + 100_000 * 0.05 / M)
    small = split_usage(inp=1000, out=M, cr=90_000)
    assert usd_of("claude-haiku-5-5", small, tmp_path / "s") == pytest.approx(
        1000 * 0.10 / M + 0.50 + 90_000 * 0.01 / M)


def test_a_model_the_table_lists_without_a_one_hour_price_uses_the_write_price(tmp_path):
    p = {"claude-sonnet": {"in": 3.0, "out": 15.0, "cache_write": 3.75, "cache_read": 0.30}}
    rows = [msg("m1", split_usage(cw1h=M))]
    assert cost.cost_of([write(tmp_path, rows)], prices=p)["usage_usd"] == pytest.approx(3.75)


# --- advisor calls: logged only in usage.iterations, never in the top-level token fields -------


def with_advisor(u, model="claude-opus-5-5", inp=M, out=M):
    adv = {"type": "advisor_message", "model": model, "input_tokens": inp, "output_tokens": out,
           "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}
    return {**u, "iterations": [{"type": "message", **u}, adv, {"type": "message", **u}]}


def test_an_advisor_call_is_priced_at_the_advisor_model_not_the_caller(tmp_path):
    u = with_advisor(split_usage(inp=2))  # caller tokens negligible
    r = cost.cost_of([write(tmp_path, [at(asst_text("x", msg_id="m", model="claude-sonnet-5-5",
                                                     usage=u), "2026-03-04T10:00:00Z")])])
    assert r["usage_usd"] == pytest.approx(4.0 + 20.0, abs=1e-3)
    assert r["by_model"]["claude-opus-5-5"]["usd"] == pytest.approx(24.0)


def test_an_advisor_call_logged_on_every_content_block_of_a_message_is_priced_once(tmp_path):
    u = with_advisor(split_usage(inp=2))
    row = at(asst_text("x", msg_id="m", model="claude-sonnet-5-5", usage=u), "2026-03-04T10:00:00Z")
    assert cost.cost_of([write(tmp_path, [row, row, row])])["usage_usd"] == pytest.approx(24.0, abs=1e-3)


def test_an_advisor_on_an_unpriced_model_warns(tmp_path):
    u = with_advisor(split_usage(inp=2), model="mystery-model-9")
    row = at(asst_text("x", msg_id="m", model="claude-sonnet-5-5", usage=u), "2026-03-04T10:00:00Z")
    assert any("mystery-model-9" in w for w in cost.cost_of([write(tmp_path, [row])])["warnings"])


def test_top_counts_the_advisor_cost_inside_the_request_that_called_it(tmp_path):
    u = with_advisor(split_usage(inp=2))
    row = at(asst_text("x", msg_id="m", model="claude-sonnet-5-5", usage=u), "2026-03-04T10:00:00Z")
    top = cost.cost_of([write(tmp_path, [row])], top=1)["top"][0]
    assert top["usd"] == pytest.approx(24.0, abs=1e-3) and top["advisor_usd"] == pytest.approx(24.0)
