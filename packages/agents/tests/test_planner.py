from agents.planner import plan_actions


def test_plan_selects_time_and_word_count() -> None:
    actions = plan_actions("现在几点，并统计「hello world」的字数")
    assert [action.tool_name for action in actions] == ["current_time", "word_count"]
    assert actions[1].tool_input == "hello world"


def test_plan_selects_calculate_and_echo() -> None:
    calculated = plan_actions("计算 12 * 3")
    echoed = plan_actions("随便说一句")
    assert calculated[0].tool_name == "calculate"
    assert calculated[0].tool_input == "12 * 3"
    assert echoed[0].tool_name == "echo"
    assert echoed[0].tool_input == "随便说一句"


def test_plan_detects_bare_expression() -> None:
    actions = plan_actions("8 / 2")
    assert actions[0].tool_name == "calculate"
    assert actions[0].tool_input == "8 / 2"


def test_plan_reads_other_quote_styles_and_full_text() -> None:
    curly = plan_actions("统计 “hello world” 的字数")
    plain = plan_actions('统计 "hello world" 的字数')
    single = plan_actions("统计 'hello world' 的字数")
    bare = plan_actions("统计这段文本的字数")
    assert curly[0].tool_input == "hello world"
    assert plain[0].tool_input == "hello world"
    assert single[0].tool_input == "hello world"
    assert bare[0].tool_input == "统计这段文本的字数"


def test_plan_ignores_expression_without_digits() -> None:
    actions = plan_actions("计算 +++")
    assert actions[0].tool_name == "calculate"
    assert actions[0].tool_input == "计算 +++"
