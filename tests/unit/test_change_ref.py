"""Which references name a GitLab release Change, besides its ID."""

from core.change_ref import matches

PAYLOAD = {
    "source": "gitlab-release-sync",
    "branch": "release/v2.4.1",
    "branch_url": "https://gitlab.com/acme/platform/ansible/-/tree/release/v2.4.1",
    "tags": ["v2.4.1-hf4", "v2.4.1-hf3", "v2.4.1"],
    "merge_requests": [
        {"iid": 1118, "title": "OPS-2247_web-proxy-timeouts-in-production",
         "source_branch": "OPS-2247_web-proxy-timeouts-in-production", "target_branch": "release/v2.4.1",
         "web_url": "https://gitlab.com/acme/platform/ansible/-/merge_requests/1118"},
        {"iid": 1052, "title": "Draft: OPS-2208 / OPS-2225: parallelize shutdown scripts",
         "source_branch": "OPS-2208-2225-patch-rel241", "target_branch": "release/v2.4.1",
         "web_url": "https://gitlab.com/acme/platform/ansible/-/merge_requests/1052"},
    ],
}


def test_branch_and_mr_references():
    assert matches(PAYLOAD, "release/v2.4.1")
    assert matches(PAYLOAD, "v2.4.1")  # the branch's version
    assert matches(PAYLOAD, "v2.4.1-hf4")  # a tag
    assert matches(PAYLOAD, "!1118")
    assert matches(PAYLOAD, "1052")
    assert matches(PAYLOAD, "https://gitlab.com/acme/platform/ansible/-/merge_requests/1118")
    assert matches(PAYLOAD, "OPS-2247_web-proxy-timeouts-in-production")
    assert matches(PAYLOAD, "ops-2225")  # ticket key in the title


def test_references_that_do_not_match():
    assert not matches(PAYLOAD, "release/v2.3.0")
    assert not matches(PAYLOAD, "!1111")
    assert not matches(PAYLOAD, "v2.4.1-hf9")
    # same MR number in another project
    assert not matches(PAYLOAD, "https://gitlab.com/other/project/-/merge_requests/1118")
    assert not matches(PAYLOAD, "RUL")  # too short to search for
