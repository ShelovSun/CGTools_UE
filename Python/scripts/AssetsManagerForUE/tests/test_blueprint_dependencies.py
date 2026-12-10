"""Whole-category dependency plans, responsive lifecycle and transactional copying."""
import copy
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import types
import unittest
from unittest import mock

from test_library_conflicts import OfflineBlueprintToolsUI
from AssetsManagerForUE.sources import (blueprintTools, blueprint_dependencies as jobs,
                                       blueprint_dependency_worker as worker,
                                       sceneTools, ue_asset_service as service)
from AssetsManagerForUE.utils import myWidget
from PySide6 import QtCore, QtWidgets


class FakeJob(QtCore.QObject):
    finished = QtCore.Signal(object)
    failed = QtCore.Signal(str)

    def __init__(self, *args):
        super().__init__()
        self.cancelled = False
        self.started = False

    def start(self):
        self.started = True

    def cancel(self):
        self.cancelled = True


class BlueprintDependencyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="category_dependencies_")
        self.root = Path(self.temp.name) / "含空格 O'Brien"
        self.content = self.root / "Source/Content"
        self.folder = self.content / "Assets/Blueprints/角色类"
        self.target = self.root / "Target/Content"
        self.target.mkdir(parents=True)
        self.seeds = [self.write("Assets/Blueprints/角色类/BP_One.uasset"),
                      self.write("Assets/Blueprints/角色类/Sub/BP_Two.uasset")]
        self.external = self.write("Characters/SM_Horse.uasset")
        self.write("Characters/SM_Horse.ubulk")
        self.write("Unrelated/T_Unused.uasset")
        self.write("Assets/Blueprints/角色类/Orphan.uexp")
        self.request = dict(folder=str(self.folder), content_root=str(self.content),
                            target_root=str(self.target))
        self.ui = None

    def write(self, relative, data=b"source package"):
        path = self.content / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def tearDown(self):
        if self.ui:
            self.ui.shutdownThreads()
            self.ui.close()
            self.ui.deleteLater()
        myWidget.Item.ThreadPool.waitForDone(3000)
        self.app.processEvents()
        QtCore.QCoreApplication.sendPostedEvents(None, QtCore.QEvent.DeferredDelete)
        self.temp.cleanup()

    def resolved(self, required=()):
        def resolve(seeds, content):
            self.assertEqual(set(seeds), {str(p).replace("\\", "/") for p in self.seeds})
            self.assertEqual(content, str(self.content))
            return [str(p) for p in self.seeds + [self.external]], list(required), ""
        return worker.execute(self.request, resolve)

    def build_ui(self):
        self.ui = OfflineBlueprintToolsUI()
        plan = service.build_folder_import_plan(self.folder, self.content, self.target)
        self.ui._categories = {"组/角色类": dict(folder=str(self.folder),
                                               content_root=str(self.content), plan=plan)}
        row = (0, "BP_One", "", "", "", "", "", "", str(self.seeds[0]), "组/角色类",
               "/Game/Assets/Blueprints/角色类/BP_One.BP_One")
        self.ui.card_list.setItems([row])
        self.ui.card_list.addItems("")
        self.ui.card_list.setCurrentRow(0)
        return self.ui

    def start_job(self, ui, unavailable=()):
        job = FakeJob()
        stub = types.SimpleNamespace(CGToolsAssetBridgeLibrary=types.SimpleNamespace(
            find_unavailable_dependency_packages=lambda names: list(unavailable)),
            Paths=types.SimpleNamespace(engine_dir=lambda: str(self.root),
                                        convert_relative_path_to_full=str))
        with mock.patch.object(blueprintTools, "unreal", stub), \
                mock.patch.object(service, "_project_content_dir", return_value=str(self.target)), \
                mock.patch.object(jobs, "BlueprintDependencyJob", return_value=job), \
                mock.patch.object(service, "build_folder_import_plan", side_effect=AssertionError("UI scan")), \
                mock.patch.object(service, "query_filesystem_state", side_effect=AssertionError("UI hash")):
            ui.loadBlueprintCategory()
        self.assertTrue(job.started)
        return job, stub

    def test_all_category_seeds_and_cross_folder_sidecars_preserve_relative_paths(self):
        result = self.resolved(["/Script/Engine", "/ExamplePlugin/Required"])
        plan = jobs.validate_result(result, self.request)
        names = {e["relative"] for e in plan["files"]}
        self.assertEqual(len(names), 5)
        self.assertIn("Characters/SM_Horse.ubulk", names)
        self.assertIn("Assets/Blueprints/角色类/Orphan.uexp", names)
        self.assertNotIn("Unrelated/T_Unused.uasset", names)
        self.assertEqual(plan["category_package_count"], 2)
        self.assertEqual(plan["package_path"], "/Game/Assets/Blueprints/角色类")
        self.assertEqual(len(plan["package_object_paths"]), 3)
        done, failed = [], []
        copy_job = service.AssetCopyWorker(plan)
        copy_job.finished.connect(done.append)
        copy_job.failed.connect(failed.append)
        copy_job.run()
        self.assertEqual(failed, [])
        self.assertEqual(len(done), 1)
        for entry in plan["files"]:
            self.assertEqual(Path(entry["target"]).read_bytes(), Path(entry["source"]).read_bytes())

    def test_source_changed_during_resolution_stops_before_any_write(self):
        def changed(seeds, content):
            self.seeds[0].write_bytes(b"changed during native scan")
            return seeds, [], ""
        with self.assertRaisesRegex(RuntimeError, "发生变化"):
            worker.execute(self.request, changed)
        self.assertEqual(list(self.target.rglob("*")), [])

    def test_added_category_file_during_resolution_requires_retry(self):
        def changed(seeds, content):
            self.write("Assets/Blueprints/角色类/New.uasset")
            return seeds, [], ""
        with self.assertRaisesRegex(RuntimeError, "列表发生变化"):
            worker.execute(self.request, changed)

    def test_invalid_native_result_is_an_error_without_copy(self):
        for value in (None, ([], [], "bad metadata"), (["bad"],)):
            with self.subTest(value=value), self.assertRaises(RuntimeError):
                worker.execute(self.request, lambda *args: value)
        self.assertFalse(list(self.target.rglob("*.uasset")))

    def test_stale_context_and_escaping_paths_rejected(self):
        result = self.resolved()
        for mutate in (lambda r: r["request"].update(target_root="Other"),
                       lambda r: r["plan"]["files"][0].update(relative="../Outside.uasset"),
                       lambda r: r["plan"]["files"][0].update(target="Other.uasset"),
                       lambda r: r["plan"].update(dependency_resolved=False)):
            invalid = copy.deepcopy(result)
            mutate(invalid)
            with self.assertRaises(RuntimeError):
                jobs.validate_result(invalid, self.request)

    def test_cancel_and_late_results_never_start_copy(self):
        ui = self.build_ui()
        previous = copy.deepcopy(ui._categories["组/角色类"]["plan"])
        job, _stub = self.start_job(ui)
        self.assertTrue(ui._operationIsRunning())
        self.assertFalse(ui.refresh_button.isEnabled())
        heartbeats = []
        QtCore.QTimer.singleShot(0, lambda: heartbeats.append(True))
        self.app.processEvents()
        self.assertEqual(heartbeats, [True])
        with mock.patch.object(ui, "_useCategoryPlan") as use:
            ui._cancelCategoryDependencies()
            ui._categoryDependenciesReady(job, self.resolved()["plan"])
        use.assert_not_called()
        self.assertTrue(job.cancelled)
        self.assertEqual(ui._categories["组/角色类"]["plan"], previous)
        self.assertTrue(ui.refresh_button.isEnabled())

    def test_cancelling_missing_dependencies_keeps_project_unchanged(self):
        ui = self.build_ui()
        missing = ["/Script/MissingPlugin", "/Game/Missing/Mesh"]
        job, stub = self.start_job(ui, missing)
        def cancel(dialog):
            self.assertEqual(dialog.windowTitle(), "蓝图依赖缺失")
            for path in missing:
                self.assertIn(path, dialog.informativeText())
            self.assertEqual(dialog.defaultButton().text(), "取消")
            next(b for b in dialog.buttons() if b.text() == "取消").click()
            return dialog.result()
        with mock.patch.object(blueprintTools, "unreal", stub), \
                mock.patch.object(service, "_project_content_dir", return_value=str(self.target)), \
                mock.patch.object(ui, "_startCategoryCopy") as start, \
                mock.patch.object(QtWidgets.QMessageBox, "exec", cancel), \
                mock.patch.object(QtWidgets.QMessageBox, "warning") as warning:
            job.finished.emit(self.resolved(missing)["plan"])
        start.assert_not_called()
        warning.assert_not_called()
        self.assertFalse(ui._operationIsRunning())
        self.assertFalse(list(self.target.rglob("*.uasset")))

    def test_ignore_choice_copies_available_files_and_retains_missing_details(self):
        ui = self.build_ui()
        missing = ["/Script/MissingPlugin", "/Game/Missing/Mesh"]
        job, stub = self.start_job(ui, missing)
        def ignore(dialog):
            next(b for b in dialog.buttons() if b.text() == "忽略继续加载").click()
            return dialog.result()
        with mock.patch.object(blueprintTools, "unreal", stub), \
                mock.patch.object(service, "_project_content_dir", return_value=str(self.target)), \
                mock.patch.object(QtWidgets.QMessageBox, "exec", ignore), \
                mock.patch.object(ui, "_useCategoryPlan") as use:
            job.finished.emit(self.resolved(missing)["plan"])
        plan = use.call_args.args[1]
        self.assertEqual(plan["missing_dependencies"], missing)
        self.assertEqual(plan["ignored_missing_dependencies"], missing)
        self.assertEqual(plan["locate_object_path"], "/Game/Assets/Blueprints/角色类/BP_One.BP_One")
        copy_job = service.AssetCopyWorker(plan)
        done, failed = [], []
        copy_job.finished.connect(done.append)
        copy_job.failed.connect(failed.append)
        copy_job.run()
        self.assertEqual(failed, [])
        self.assertEqual(len(done), 1)
        for entry in plan["files"]:
            self.assertEqual(Path(entry["source"]).read_bytes(), Path(entry["target"]).read_bytes())
        def register(plan, **kwargs):
            plan.update(state="ready", message="分类蓝图已完整加载")
            return plan
        with mock.patch.object(service, "refresh_asset_registry", side_effect=register), \
                mock.patch.object(ui, "_flushBlueprintBrowserSync"):
            ui._registerCategoryPlan("组/角色类", done[0])
        self.assertEqual(done[0]["state"], "partial")
        self.assertIn("已忽略 2 个缺失依赖", done[0]["message"])

    def test_copy_requires_every_missing_dependency_to_be_explicitly_ignored(self):
        plan = self.resolved()["plan"]
        plan["missing_dependencies"] = ["/Game/MissingOne", "/Script/MissingTwo"]
        for ignored in ([], ["/Game/MissingOne"]):
            with self.subTest(ignored=ignored):
                plan["ignored_missing_dependencies"] = ignored
                copy_job = service.AssetCopyWorker(plan)
                failed, done = [], []
                copy_job.failed.connect(failed.append)
                copy_job.finished.connect(done.append)
                copy_job.run()
                self.assertEqual(len(failed), 1)
                self.assertEqual(done, [])
                self.assertFalse([p for p in self.target.rglob("*") if p.is_file()])

    def test_request_keeps_original_blueprint_when_selection_changes(self):
        ui = self.build_ui()
        job, stub = self.start_job(ui)
        ui.card_list.setCurrentItem(None)
        with mock.patch.object(blueprintTools, "unreal", stub), \
                mock.patch.object(service, "_project_content_dir", return_value=str(self.target)), \
                mock.patch.object(ui, "_useCategoryPlan") as use:
            job.finished.emit(self.resolved()["plan"])
        self.assertEqual(use.call_args.args[1]["locate_object_path"],
                         "/Game/Assets/Blueprints/角色类/BP_One.BP_One")

    def test_browser_sync_waits_for_copy_cleanup_and_locates_original_card(self):
        ui = self.build_ui()
        plan = self.resolved()["plan"]
        plan["locate_object_path"] = "/Game/Assets/Blueprints/角色类/BP_One.BP_One"
        ui._copy_thread = mock.Mock()
        def register(plan, **kwargs):
            plan.update(state="ready", message="分类蓝图已完整加载", missing_files=[], different_files=[])
            return plan
        with mock.patch.object(service, "refresh_asset_registry", side_effect=register), \
                mock.patch.object(QtCore.QTimer, "singleShot") as timer:
            ui._registerCategoryPlan("组/角色类", plan)
            timer.assert_not_called()
            ui.card_list.setCurrentItem(None)
            ui._copyThreadFinished()
            self.assertEqual(timer.call_args.args[0], 80)
        callback = timer.call_args.args[1]
        registry = types.SimpleNamespace(is_loading_assets=lambda: False)
        stub = types.SimpleNamespace(AssetRegistryHelpers=types.SimpleNamespace(get_asset_registry=lambda: registry))
        with mock.patch.object(blueprintTools, "unreal", stub), \
                mock.patch.object(service, "_project_content_dir", return_value=str(self.target)), \
                mock.patch.object(service, "sync_to_content_browser", return_value=True) as sync:
            callback()
        sync.assert_called_once_with(plan["locate_object_path"], load_asset=False)

    def test_failed_reload_or_skipped_selected_package_does_not_auto_locate(self):
        ui = self.build_ui()
        for result in (dict(state="error"), dict(state="partial", reload_error="failed reload"),
                       dict(state="partial", missing_files=["Assets/Blueprints/角色类/BP_One.uasset"])):
            with self.subTest(result=result):
                plan = self.resolved()["plan"]
                plan["locate_object_path"] = "/Game/Assets/Blueprints/角色类/BP_One.BP_One"
                plan.update(missing_files=[], different_files=[])
                def register(plan, **kwargs):
                    plan.update(result)
                    return plan
                with mock.patch.object(service, "refresh_asset_registry", side_effect=register), \
                        mock.patch.object(QtCore.QTimer, "singleShot") as timer:
                    ui._registerCategoryPlan("组/角色类", plan)
                timer.assert_not_called()

    def test_browser_retries_only_while_registry_busy_and_stops_on_close_or_new_request(self):
        ui = self.build_ui()
        plan = self.resolved()["plan"]
        plan["locate_object_path"] = "/Game/Assets/Blueprints/角色类/BP_One.BP_One"
        pending = ("组/角色类", plan)
        registry = types.SimpleNamespace(is_loading_assets=lambda: True)
        stub = types.SimpleNamespace(AssetRegistryHelpers=types.SimpleNamespace(get_asset_registry=lambda: registry))
        with mock.patch.object(blueprintTools, "unreal", stub), \
                mock.patch.object(service, "_project_content_dir", return_value=str(self.target)), \
                mock.patch.object(service, "sync_to_content_browser", return_value=False) as sync, \
                mock.patch.object(QtCore.QTimer, "singleShot") as timer:
            ui._syncBlueprintBrowser(pending, ui._browser_sync_generation)
            self.assertEqual(timer.call_args.args[0], 150)
            retry = timer.call_args.args[1]
            timer.reset_mock()
            ui._syncBlueprintBrowser(pending, ui._browser_sync_generation, 19)
            timer.assert_not_called()
            sync.assert_not_called()
            registry.is_loading_assets = lambda: False
            ui._syncBlueprintBrowser(pending, ui._browser_sync_generation)
            sync.assert_called_once()
            timer.assert_not_called()
            sync.reset_mock()
            ui._browser_sync_generation += 1
            retry()
            ui._closed = True
            ui._syncBlueprintBrowser(pending, ui._browser_sync_generation)
            sync.assert_not_called()

    def test_metadata_browser_sync_does_not_load_blueprint(self):
        path = "/Game/Assets/Blueprints/角色类/BP_One.BP_One"
        library = types.SimpleNamespace(load_asset=mock.Mock(side_effect=AssertionError("unneeded BP load")),
            does_asset_exist=mock.Mock(return_value=True), sync_browser_to_objects=mock.Mock())
        folders = mock.Mock()
        stub = types.SimpleNamespace(EditorAssetLibrary=library,
            AssetRegistryHelpers=types.SimpleNamespace(get_asset_registry=lambda:
                types.SimpleNamespace(is_loading_assets=lambda: False)),
            EditorUtilityLibrary=types.SimpleNamespace(sync_browser_to_folders=folders))
        with mock.patch.object(service, "unreal", stub):
            self.assertTrue(service.sync_to_content_browser(path, load_asset=False))
        library.load_asset.assert_not_called()
        library.sync_browser_to_objects.assert_called_once_with([path])
        folders.assert_called_once_with(["/Game/Assets/Blueprints/角色类"])

    def test_ignored_only_warning_keeps_locate_and_open_menu_available(self):
        ui = self.build_ui()
        ui.resize(1000, 600)
        ui.show()
        self.app.processEvents()
        item = ui.card_list.currentItem()
        path = "/Game/Assets/Blueprints/角色类/BP_One.BP_One"
        for ignored, missing_files, expected in ((["/Game/Residual"], [], True),
                (["/Game/Residual"], ["Assets/Blueprints/角色类/BP_One.uasset"], False),
                (None, [], False), ([], [], False)):
            plan = dict(ignored_missing_dependencies=ignored, missing_files=missing_files)
            item.setUEState("partial", "已忽略 1 个缺失依赖", plan)
            item.setUEMainObjectPath(path)
            def inspect(menu, *args):
                actions = {action.text(): action for action in menu.actions()}
                self.assertEqual(actions["在内容浏览器中定位"].isEnabled(), expected)
                self.assertEqual(actions["打开资源"].isEnabled(), expected)
            with mock.patch.object(QtWidgets.QMenu, "exec_", inspect):
                ui._showContextMenu(ui.card_list.visualItemRect(item).center())

    def test_target_project_changed_while_resolving_is_rejected(self):
        ui = self.build_ui()
        job, stub = self.start_job(ui)
        with mock.patch.object(blueprintTools, "unreal", stub), \
                mock.patch.object(service, "_project_content_dir", return_value="Different/Content"), \
                mock.patch.object(ui, "_useCategoryPlan") as use, \
                mock.patch.object(QtWidgets.QMessageBox, "warning"):
            job.finished.emit(self.resolved()["plan"])
        use.assert_not_called()

    def test_shutdown_cancels_owned_job_and_ignores_late_failure(self):
        ui = self.build_ui()
        job, _stub = self.start_job(ui)
        with mock.patch.object(QtWidgets.QMessageBox, "warning") as warning:
            ui.shutdownThreads()
            ui._categoryDependenciesFailed(job, "late error")
        warning.assert_not_called()
        self.assertTrue(job.cancelled)

    def test_sources_changed_after_plan_does_not_overwrite_targets(self):
        plan = self.resolved()["plan"]
        self.external.write_bytes(b"different published source")
        failed, done = [], []
        copy_job = service.AssetCopyWorker(plan)
        copy_job.failed.connect(failed.append)
        copy_job.finished.connect(done.append)
        copy_job.run()
        self.assertEqual(done, [])
        self.assertEqual(len(failed), 1)
        self.assertIn("发生变化", failed[0])
        self.assertFalse(list(self.target.rglob("*.uasset")))

    def test_cross_folder_conflict_uses_existing_per_file_chooser(self):
        local = self.target / "Characters/SM_Horse.uasset"
        local.parent.mkdir(parents=True)
        local.write_bytes(b"local changed mesh")
        plan = self.resolved()["plan"]
        self.assertEqual(plan["state"], "conflict")
        ui = self.build_ui()
        def choose(dialog):
            tree = dialog.findChild(QtWidgets.QTreeWidget, "UEConflictTree")
            names = [tree.topLevelItem(i).data(0, QtCore.Qt.UserRole)
                     for i in range(tree.topLevelItemCount())]
            self.assertIn("Characters/SM_Horse.uasset", names)
            self.assertIn("Assets/Blueprints/角色类/BP_One.uasset", names)
            next(b for b in dialog.findChildren(QtWidgets.QPushButton) if b.text() == "取消").click()
            return dialog.result()
        with mock.patch.object(sceneTools._UEConflictDialog, "exec", choose), \
                mock.patch.object(ui, "_startCategoryCopy") as start:
            ui._useCategoryPlan("组/角色类", plan)
        start.assert_not_called()
        self.assertEqual(local.read_bytes(), b"local changed mesh")

    def test_owned_child_cancel_is_async_and_suppresses_result(self):
        job = jobs.BlueprintDependencyJob(self.root, self.folder, self.content, self.target)
        process = QtCore.QProcess(job)
        job.process = process
        process.finished.connect(job._finished)
        jobs._LIVE_JOBS.add(job)
        process.start(sys.executable, ["-c", "import time; time.sleep(30)"])
        self.assertTrue(process.waitForStarted(3000))
        failed, done = [], []
        job.failed.connect(failed.append)
        job.finished.connect(done.append)
        with mock.patch.object(QtCore.QProcess, "waitForFinished", side_effect=AssertionError("UI wait")):
            job.cancel()
        deadline = time.monotonic() + 5
        while job.process is not None and time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(.002)
        self.assertIsNone(job.process)
        self.assertNotIn(job, jobs._LIVE_JOBS)
        self.assertEqual(failed + done, [])

    def test_category_registry_refresh_does_not_load_a_representative_blueprint(self):
        plan = self.resolved()["plan"]
        plan.update(missing_files=[], different_files=[], state="ready")
        stub = types.SimpleNamespace(EditorAssetLibrary=types.SimpleNamespace(does_asset_exist=lambda path: True),
            AssetRegistryHelpers=types.SimpleNamespace(get_asset_registry=lambda: types.SimpleNamespace(
                scan_paths_synchronous=lambda *args: None)))
        with mock.patch.object(service, "unreal", stub), \
                mock.patch.object(service, "reload_overwritten_packages"), \
                mock.patch.object(service, "resolve_placeable_object_path", side_effect=AssertionError("unneeded load")):
            service.refresh_asset_registry(plan, require_placeable=False, resolve_main=False)
        self.assertEqual(plan["state"], "ready")

    def test_source_changed_while_staging_rolls_back_without_exposing_packages(self):
        plan = self.resolved()["plan"]
        failed, done = [], []
        copy_job = service.AssetCopyWorker(plan)
        copy_job.progress.connect(lambda *args: self.external.write_bytes(b"changed during staging"))
        copy_job.failed.connect(failed.append)
        copy_job.finished.connect(done.append)
        copy_job.run()
        self.assertEqual(done, [])
        self.assertEqual(len(failed), 1)
        self.assertIn("发生变化", failed[0])
        self.assertFalse([p for p in self.target.rglob("*") if p.is_file()])


if __name__ == "__main__":
    unittest.main(verbosity=2)
