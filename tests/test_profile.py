import copy
import unittest

from support import base_profile, judge

from agent_ready.profile import validate_profile_data


def problems(data):
    return "\n".join(validate_profile_data(data))


def with_component(index, **changes):
    data = base_profile()
    data["components"][index].update(changes)
    return data


class ProfileValidationTest(unittest.TestCase):
    def test_sample_profile_is_valid(self):
        self.assertEqual(validate_profile_data(base_profile()), [])

    def test_missing_top_level_fields(self):
        data = base_profile()
        for key in ("must_read", "budgets", "authority"):
            data.pop(key)
        text = problems(data)
        for key in ("must_read", "budgets", "authority"):
            self.assertIn(f"profile.{key}: 缺少字段", text)

    def test_unknown_fields_rejected(self):
        data = base_profile(owner_facts="相机只能用 50mm 刷机")
        data["components"][0]["notes"] = "抄进来的事实"
        text = problems(data)
        self.assertIn("profile.owner_facts: 未知字段", text)
        self.assertIn("components[app].notes: 未知字段", text)

    def test_version_must_be_2(self):
        self.assertIn("profile.version: 必须是 2", problems(base_profile(version=1)))

    def test_type_is_single_choice(self):
        text = problems(with_component(0, type=["cli-tool", "library"]))
        self.assertIn("type: 只能单选", text)
        self.assertIn("type: 必须是", problems(with_component(0, type="service")))

    def test_null_type_cannot_be_product(self):
        self.assertIn("不能是产品组件", problems(with_component(2, product=True)))

    def test_field_types(self):
        text = problems(with_component(0, product="yes", risk="cheap", paths=[]))
        self.assertIn("product: 必须是布尔值", text)
        self.assertIn("risk: 必须是", text)
        self.assertIn("paths: 必须是非空列表", text)
        self.assertIn("paths[0]: 必须是仓库内的相对路径", problems(with_component(0, paths=["/etc/"])))
        self.assertIn("paths[0]: 必须是仓库内的相对路径", problems(with_component(0, paths=["../x"])))

    def test_missing_component_fields(self):
        data = base_profile()
        del data["components"][0]["risk"]
        del data["components"][0]["type"]
        text = problems(data)
        self.assertIn("components[app].risk: 缺少字段", text)
        self.assertIn("components[app].type: 缺少字段", text)

    def test_judge_needs_five_fields(self):
        broken = judge()
        del broken["gaps"]
        del broken["setup_cmd"]
        text = problems(with_component(0, judge=broken))
        self.assertIn("judge.gaps: 缺少字段", text)
        self.assertIn("judge.setup_cmd: 缺少字段", text)

    def test_judge_field_types(self):
        broken = judge(timeout_s=0, env=["BAD-NAME"], safe_in_copy="yes")
        broken["cmd"] = "  "
        text = problems(with_component(0, judge=broken))
        self.assertIn("judge.cmd: 必须是非空命令", text)
        self.assertIn("judge.timeout_s: 必须是正整数", text)
        self.assertIn("不是合法的环境变量名", text)
        self.assertIn("judge.safe_in_copy: 必须是布尔值", text)
        self.assertIn("timeout_s: 必须是正整数", problems(with_component(0, judge=judge(timeout_s=True))))

    def test_human_residual_needs_name(self):
        text = problems(with_component(0, human_residuals=[{"source": "AGENTS.md#底线"}]))
        self.assertIn("name: 必须有稳定名字", text)
        text = problems(with_component(0, human_residuals=[{"name": "实拍", "source": "a"},
                                                           {"name": "实拍", "source": "b"}]))
        self.assertIn("name 有重复", text)

    def test_overlapping_paths(self):
        data = base_profile()
        data["components"][1]["paths"] = ["app/tests/"]
        self.assertIn("落在 app 的 app 里，要在 app.exclude_paths 里排除", problems(data))
        data["components"][0]["exclude_paths"] = ["app/tests/"]
        self.assertEqual(validate_profile_data(data), [])
        same = base_profile()
        same["components"][1]["paths"] = ["app"]
        self.assertIn("路径重叠：app", problems(same))

    def test_exclude_must_be_inside_own_paths(self):
        self.assertIn("不在本组件的路径之内", problems(with_component(0, exclude_paths=["tools/"])))

    def test_duplicate_ids(self):
        data = base_profile()
        data["components"][1]["id"] = "app"
        self.assertIn("id 重复：app", problems(data))

    def test_pointers_not_copied_content(self):
        data = base_profile()
        data["authority"]["source"] = "第一条：不许推送。\n第二条：不许刷机。"
        data["knowledge"]["decisions"] = "x" * 300
        text = problems(data)
        self.assertIn("profile.authority.source: 只写指针", text)
        self.assertIn("profile.knowledge.decisions: 只写指针", text)

    def test_budgets(self):
        text = problems(base_profile(budgets={"must_read_bytes": -1, "dir_size_max": 5}))
        self.assertIn("must_read_bytes: 必须是非负整数", text)
        self.assertIn("profile.budgets.dir_size_max: 未知字段", text)

    def test_todo_blocks_validation(self):
        data = copy.deepcopy(base_profile())
        data["components"][0]["risk"] = "TODO: reversible / costly / irreversible"
        text = problems(data)
        self.assertIn("components[0].risk: 含 TODO，待主人确认", text.replace("profile.", ""))
        self.assertNotIn("risk: 必须是", text)

    def test_interfaces_with_must_exist(self):
        self.assertIn("没有组件 web", problems(with_component(0, interfaces_with=["web"])))


if __name__ == "__main__":
    unittest.main()
