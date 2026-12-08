"""Every rule example in the README must compile, so the docs can't drift from the code."""

import json
import re
from pathlib import Path

import pytest

from app.engine import compile_ruleset

README = (Path(__file__).parents[2] / "README.md").read_text()
EXAMPLES = re.findall(r"```json\n(.*?)```", README.split("## Rule examples")[1].split("\n## ")[0], re.DOTALL)


def test_there_is_an_example_per_rule_type():
    types = {json.loads(block)["benefit"]["type"] for block in EXAMPLES}
    assert types == {"percent_off", "fixed_off", "buy_x_get_y", "bundle_price", "order_fixed_off", "order_percent_off"}


@pytest.mark.parametrize("block", EXAMPLES, ids=lambda b: json.loads(b)["id"])
def test_readme_rule_example_compiles(block):
    compile_ruleset({"version": 1, "rules": [json.loads(block)]})
