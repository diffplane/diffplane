"""Validation of Terraform state files (tfstate_parser plugin)."""

import copy

from plugins.tfstate_parser.validation import validate_state
from plugins.tfstate_parser.plugin import TerraformStateParserPlugin, parse_resources, summarize_resource_diff

AWS = 'provider["registry.terraform.io/hashicorp/aws"]'
LINEAGE = "f3b392ac-7945-4df3-a178-9e6e3c98dc1c"


def state(**overrides):
    base = {
        "version": 4,
        "terraform_version": "1.8.0",
        "serial": 7,
        "lineage": LINEAGE,
        "outputs": {"vpc_id": {"value": "vpc-1", "type": "string"}},
        "resources": [
            {"mode": "managed", "type": "aws_vpc", "name": "main", "provider": AWS,
             "instances": [{"schema_version": 1, "attributes": {"id": "vpc-1"}}]},
            {"mode": "managed", "type": "aws_subnet", "name": "private", "provider": AWS,
             "instances": [{"index_key": i, "schema_version": 1, "attributes": {"id": f"subnet-{i}"},
                            "dependencies": ["aws_vpc.main"]} for i in range(2)]},
        ],
    }
    base.update(overrides)
    return base


def messages(result, severity=None):
    return [f["message"] for f in result["findings"] if severity is None or f["severity"] == severity]


def paths(result, severity):
    return [f["path"] for f in result["findings"] if f["severity"] == severity]


def test_a_well_formed_state_is_valid():
    result = validate_state(state())
    assert result["valid"], result["findings"]
    assert result["findings"] == []
    assert result["instances"] == 3


def test_not_an_object():
    assert not validate_state([1, 2])["valid"]


def test_top_level_fields():
    s = state(version=3, serial=-1, lineage="")
    del s["terraform_version"]
    result = validate_state(s)
    assert not result["valid"]
    assert {"/version", "/serial", "/lineage"} <= set(paths(result, "error"))
    assert any("terraform_version" in m for m in messages(result, "warning"))


def test_non_uuid_lineage_is_a_warning():
    result = validate_state(state(lineage="my-lineage"))
    assert result["valid"]
    assert paths(result, "warning") == ["/lineage"]


def test_duplicate_resource_address():
    s = state()
    s["resources"].append(copy.deepcopy(s["resources"][0]))
    result = validate_state(s)
    assert not result["valid"]
    assert any("already declared" in m for m in messages(result, "error"))


def test_index_keys():
    s = state()
    s["resources"][1]["instances"][1]["index_key"] = "b"     # mixes count and for_each
    s["resources"][0]["instances"].append({"attributes": {"id": "vpc-2"}})   # two unkeyed instances
    result = validate_state(s)
    errors = messages(result, "error")
    assert any("mix integer and string" in m for m in errors)
    assert any("appears more than once" in m for m in errors)


def test_bad_names_module_and_provider():
    s = state()
    s["resources"][0].update(name="1bad", module="modules/x", provider="aws")
    result = validate_state(s)
    assert {"/resources/0/name", "/resources/0/module", "/resources/0/provider"} <= set(paths(result, "error"))


def test_provider_that_does_not_match_the_type():
    s = state()
    s["resources"][0]["provider"] = 'provider["registry.terraform.io/hashicorp/google"]'
    result = validate_state(s)
    assert result["valid"]
    assert "/resources/0/provider" in paths(result, "warning")


def test_aliased_provider_in_a_module_is_accepted():
    s = state()
    s["resources"][0].update(module="module.net[0].module.vpc", provider='module.net.provider["registry.terraform.io/hashicorp/aws"].east')
    for inst in s["resources"][1]["instances"]:
        inst["dependencies"] = ["module.net[0].module.vpc.aws_vpc.main"]
    assert validate_state(s)["findings"] == []


def test_dangling_dependency_and_cycle():
    s = state()
    s["resources"][1]["instances"][0]["dependencies"] = ["aws_vpc.gone"]
    s["resources"][0]["instances"][0]["dependencies"] = ["aws_subnet.private"]   # vpc <-> subnet
    result = validate_state(s)
    assert any("not in this state" in m for m in messages(result, "warning"))
    assert any(m.startswith("Dependency cycle") for m in messages(result, "error"))


def test_tainted_and_bad_status():
    s = state()
    s["resources"][0]["instances"][0]["status"] = "tainted"
    s["resources"][1]["instances"][0]["status"] = "deposed"
    result = validate_state(s)
    assert any("tainted" in m for m in messages(result, "info"))
    assert "/resources/1/instances/0/status" in paths(result, "error")


def test_secret_looking_output_not_marked_sensitive():
    s = state(outputs={"db_password": {"value": "x", "type": "string"}, "api_token": {"value": "y", "type": "string", "sensitive": True}})
    result = validate_state(s)
    assert paths(result, "warning") == ["/outputs/db_password"]


def test_history_lineage_and_serial():
    latest = {"id": 3, "serial": 7, "lineage": LINEAGE, "terraform_version": "1.9.0"}
    result = validate_state(state(), latest)
    assert "/serial" in paths(result, "warning")
    assert "/terraform_version" in paths(result, "warning")
    assert validate_state(state(serial=8, terraform_version="1.9.0"), latest)["findings"] == []
    other = validate_state(state(lineage="00000000-0000-0000-0000-000000000000", serial=8), latest)
    assert "/lineage" in paths(other, "error")


def test_findings_are_ordered_by_severity():
    s = state(lineage="x", serial="7")
    result = validate_state(s)
    severities = [f["severity"] for f in result["findings"]]
    assert severities == sorted(severities, key=["error", "warning", "info"].index)


def test_resource_diff():
    before = parse_resources(state())
    after_state = state()
    after_state["resources"][0]["instances"][0]["attributes"]["cidr_block"] = "10.0.0.0/16"
    after_state["resources"][1]["instances"].pop()
    after_state["resources"][1]["instances"][0]["status"] = "tainted"
    diff = summarize_resource_diff(before, parse_resources(after_state))
    assert diff["removed"] == ["aws_subnet.private[1]"]
    assert diff["added"] == []
    changed = {m["address"]: m["changes"] for m in diff["modified"]}
    assert "cidr_block" in changed["aws_vpc.main"]
    assert "(status)" in changed["aws_subnet.private[0]"]


def test_plugin_ships_its_page():
    ui = TerraformStateParserPlugin().load_ui_manifest()
    assert ui["section"] == "tfstate"
    assert ui["html"] == "/plugins/tfstate_parser/section.html"
    assert ui["scripts"] == ["/plugins/tfstate_parser/tfstate.js"]
    web = TerraformStateParserPlugin().web_dir
    for name in ("section.html", "tfstate.js", "tfstate.css"):
        assert (web / name).is_file()
