"""One read-only category dependency request in an isolated UE commandlet.

Never open the source project or load its packages. The native bridge reads
AssetRegistry metadata; only JSON/log files in this local job directory change.
"""
import importlib.util
import json
import os
from pathlib import Path
import sys
import traceback


def execute(request, resolver):
    spec = importlib.util.spec_from_file_location(
        "cgtools_dependency_service", str(Path(__file__).with_name("ue_asset_service.py")))
    service = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(service)
    base = service.build_folder_import_plan(
        request["folder"], request["content_root"], request["target_root"])
    if not base.get("files") or base.get("state") == "error":
        raise RuntimeError(base.get("message") or "分类中没有可加载的包")
    seeds = [entry["source"] for entry in base["files"]
             if entry["extension"] in service.PRIMARY_EXTENSIONS]
    before = {path: service.source_file_signature(path) for path in seeds}
    if not seeds:
        raise RuntimeError("分类中没有可解析的主包")
    values = resolver(seeds, request["content_root"])
    if not isinstance(values, (tuple, list)):
        raise RuntimeError("原生桥未能读取分类依赖：{0}".format(values))
    values = list(values)
    success = values.pop(0) if values and isinstance(values[0], bool) else True
    if len(values) != 3:
        raise RuntimeError("原生桥返回了无法识别的依赖结果")
    package_files, required, error = values
    if not success or error or not package_files:
        raise RuntimeError(str(error or "原生桥无法解析分类依赖"))
    resolved = set()
    real_root = os.path.normcase(os.path.realpath(request["content_root"]))
    for path in package_files:
        path = str(path)
        real_file = os.path.normcase(os.path.realpath(path))
        if (os.path.commonpath((real_root, real_file)) != real_root
                or os.path.splitext(path)[1].lower() not in service.PRIMARY_EXTENSIONS
                or not os.path.isfile(path)):
            raise RuntimeError("依赖包不存在或不在源 Content 内")
        resolved.add(os.path.normcase(os.path.abspath(path)))
    if not {os.path.normcase(os.path.abspath(path)) for path in seeds}.issubset(resolved):
        raise RuntimeError("依赖解析未覆盖整个分类，已停止加载")
    for path, signature in before.items():
        if service.source_file_signature(path) != signature:
            raise RuntimeError("解析期间分类文件发生变化，请重新加载")
    # Re-enumerate to catch added/removed category packages during analysis.
    current = service.build_folder_import_plan(
        request["folder"], request["content_root"], request["target_root"])
    if {e["source"] for e in current["files"]} != {e["source"] for e in base["files"]}:
        raise RuntimeError("解析期间分类文件列表发生变化，请重新加载")
    plan = service._build_package_file_import_plan(
        list(package_files), request["content_root"], seeds[0], request["target_root"],
        dependency_resolved=True)
    # Retain ALL category files, including orphan sidecars, and its folder identity.
    entries = {os.path.normcase(e["source"]): e for e in plan["files"]}
    entries.update({os.path.normcase(e["source"]): e for e in base["files"]})
    plan["files"] = sorted(entries.values(), key=lambda e: (
        e["extension"] in service.PRIMARY_EXTENSIONS, e["relative"].lower()))
    for key in ("asset_root", "target_folder", "package_path"):
        plan[key] = base[key]
    plan["main_object_path"] = ""
    plan["category_package_count"] = len(seeds)
    plan["required_dependency_packages"] = sorted(set(str(v) for v in required))
    for entry in plan["files"]:
        entry["source_signature"] = service.source_file_signature(entry["source"])
    plan = service.query_filesystem_state(plan, verify_content=True)
    return {"request": request, "plan": plan}


def main():
    job = Path(os.environ["CGTOOLS_BLUEPRINT_DEPENDENCY_JOB"])
    try:
        request = json.loads((job / "request.json").read_text(encoding="utf-8"))
        sys.path.insert(0, request["qt_site"])
        import unreal
        bridge = getattr(unreal, "CGToolsAssetBridgeLibrary", None)
        resolver = getattr(bridge, "resolve_external_category_dependencies", None)
        if resolver is None:
            raise RuntimeError("请更新 CGToolsAssetBridge 至 1.3.4 并重启 UE")
        result = execute(request, resolver)
    except BaseException as exc:
        result = {"error": str(exc)}
        (job / "error.txt").write_text(traceback.format_exc(), encoding="utf-8")
    temporary = job / "result.writing.json"
    temporary.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
    os.replace(str(temporary), str(job / "result.json"))


if __name__ == "__main__":
    main()
