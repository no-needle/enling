"""开发工具与网关共用字段校验，离线检查无需加载任何业务目录。"""

def _validate_forms(forms):
    """只允许普通文本和布尔字段。排除原型键、内部调度参数以及重复字段。"""
    for job, spec in forms.items():
        if (not job.isidentifier() or not isinstance(spec, dict)
                or set(spec) - {"fields", "hint", "hide_workflow_name"}
                or not isinstance(spec.get("fields", []), list)
                or not isinstance(spec.get("hint", ""), str)
                or type(spec.get("hide_workflow_name", False)) is not bool):
            raise ValueError(f"应用表单声明无效 {job}")
        seen = set()
        for field in spec.get("fields", []):
            key = field.get("key") if isinstance(field, dict) else None
            if (not isinstance(key, str) or not key.isidentifier() or key.startswith("_")
                    or key in {"constructor", "prototype"} or key in seen
                    or set(field) != {"key", "label", "type"}
                    or field["type"] not in ("text", "boolean")
                    or not isinstance(field["label"], str) or not field["label"].strip()):
                raise ValueError(f"表单字段无效 {job}.{key}")
            seen.add(key)
    return forms
