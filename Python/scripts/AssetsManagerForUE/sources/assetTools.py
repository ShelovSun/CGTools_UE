#!/usr/bin/env python
# -*- coding: utf-8 -*-
# <AssetsManager_UE>Created: 19/10/2020 by Sunxh<175702994@qq.com>
# UI 已由 .ui + QUiLoader 改为纯 Python 代码搭建（build_ui），彻底绕开 QtUiTools 冷启动。

import os
import sys
import time
import unreal

# 添加venv路径，确保UE能找到PySide6
scriptsPath = os.path.split(os.path.realpath(__file__))[0].replace('\\', '/')
venv_path = r"Y:/MCCTools/src/venv/Lib/site-packages"
if venv_path not in sys.path:
    sys.path.insert(0, venv_path)

from PySide6 import QtWidgets, QtCore, QtGui

from functools import partial
from ..utils import assetFunctions, messageBox, myWidget, thumbnail_update, search_diagnostics
from ..utils.source_folder_menu import open_source_folder
from ..config import commonSetting, databaseHost
from . import action_service, asset_fbx_service, ue_asset_service, status_edit_service, asset_crud_ui
from .action_batch import ActionBatch, ActionImportProgress, suspend_window_callbacks
from . import action_import_diagnostics
from . import action_import_service

_FLAT = "border-style: flat; background: transparent;"
_DRAINING_THREAD_JOBS = []


def _releaseDrainingJob(job):
    try:
        _DRAINING_THREAD_JOBS.remove(job)
    except ValueError:
        pass


def _fetch_database(user, password, project, asset_type, settings=None):
    """后台线程可调用的纯数据库查询；不接触任何 Qt 控件。"""
    import psycopg2

    conn = None
    cur = None
    query = '''
         SELECT "asset.date", "asset.name", "asset.zh_name", "asset.mod_artist", "asset.mod_status",
         "asset.rig_artist", "asset.rig_status", "asset.icon", "asset.note",
         "asset.ue_status", "asset.ue_artist"
         FROM public."asset"
         WHERE "asset.type" = %s;
         '''
    try:
        host = databaseHost(settings)
        conn = psycopg2.connect(
            database=project,
            user=user,
            password=password,
            host=host,
            port="5432",
            connect_timeout=4,
        )
        cur = conn.cursor()
        cur.execute(query, (asset_type,))
        return cur.fetchall()
    finally:
        if cur is not None:
            cur.close()
        if conn is not None:
            conn.close()


class _StartupSignals(QtCore.QObject):
    loaded = QtCore.Signal(object)
    failed = QtCore.Signal(str)


class _StartupTask(QtCore.QRunnable):
    """首次网络配置 + PostgreSQL 查询，完整运行在后台线程。"""

    def __init__(self, user, password, is_sql, project_index, type_index):
        super(_StartupTask, self).__init__()
        self.signals = _StartupSignals()
        self.user = user
        self.password = password
        self.is_sql = is_sql
        self.project_index = project_index
        self.type_index = type_index

    @staticmethod
    def _index(value, count):
        try:
            value = int(value)
        except (TypeError, ValueError):
            value = 0
        return max(0, min(value, count - 1)) if count else -1

    def run(self):
        try:
            settings = commonSetting(force_reload=True)
            projects = list(settings.get("DataBase") or [])
            asset_types = list(settings.get("type") or [])
            project_index = self._index(self.project_index, len(projects))
            type_index = self._index(self.type_index, len(asset_types))
            rows = []
            if self.is_sql and project_index >= 0 and type_index >= 0:
                rows = _fetch_database(
                    self.user,
                    self.password,
                    projects[project_index],
                    asset_types[type_index],
                    settings=settings,
                )
            self.signals.loaded.emit({
                "settings": settings,
                "project_index": project_index,
                "type_index": type_index,
                "rows": rows,
            })
        except Exception as exc:
            self.signals.failed.emit(str(exc))


class _QuerySignals(QtCore.QObject):
    loaded = QtCore.Signal(int, object)
    failed = QtCore.Signal(int, str)


class _QueryTask(QtCore.QRunnable):
    """项目/类型切换和刷新使用的后台数据库查询。"""

    def __init__(self, generation, user, password, project, asset_type):
        super(_QueryTask, self).__init__()
        self.signals = _QuerySignals()
        self.generation = generation
        self.user = user
        self.password = password
        self.project = project
        self.asset_type = asset_type

    def run(self):
        try:
            rows = _fetch_database(
                self.user, self.password, self.project, self.asset_type)
            self.signals.loaded.emit(self.generation, rows)
        except Exception as exc:
            self.signals.failed.emit(self.generation, str(exc))


# 进程级数据线程池不隶属于窗口；关闭窗口时不会等待仍在网络超时中的查询。
_DATA_THREAD_POOL = QtCore.QThreadPool()
_DATA_THREAD_POOL.setMaxThreadCount(2)


class AssetToolsUI(QtWidgets.QWidget):
    scriptsPath = os.path.split(os.path.realpath(__file__))[0].replace('\\', '/').replace('sources', '')

    def __init__(self, isSQL=True,
                 user="",
                 password=""):
        super(AssetToolsUI, self).__init__()

        self.isSQL = isSQL
        self.user = user
        self.password = password
        self.tempPath = "{}/AssetsManagerIconTemp".format(os.environ.get('TEMP'))

        self.isList = False
        self._current_sort = (0, True)  # 默认排序：按日期(列0)降序(reverse=True)，最新在前
        self._state_generation = 0
        self._state_jobs = []
        self._state_cache = {}
        self._state_pending = set()
        self._state_requests = {}
        self._state_items = {}
        self._state_item_keys = {}
        self._state_target = ""
        self._state_closed = False
        self._copy_thread = None
        self._copy_worker = None
        self._copy_item_key = ""
        self._copy_plan = None
        self._action_batch = ActionBatch(self)
        self._action_batch.itemRequested.connect(self._runActionBatchItem)
        self._action_batch.finished.connect(self._onActionBatchFinished)
        self._action_batch_result = None
        self._action_load_message = ""
        self._action_batch_dispatching = False
        self._action_import_running = False
        self._action_import_result = None
        self._load_check = ue_asset_service.AssetLoadCheck(self)
        self._load_check.finished.connect(self._onLoadChecked)

        self._query_generation = 0
        self._query_tasks = {}
        self._startup_task = None
        self._data_pool = _DATA_THREAD_POOL

        # 同步搭建界面（纯控件、无 I/O，秒级）→ 窗口一显示即最终布局，不闪。
        self.build_ui()
        self._status_editor = status_edit_service.StatusEditor(
            self, "asset", self._statusContext)
        self._status_editor.saved.connect(self._statusSaved)
        self._record_controller = asset_crud_ui.RecordController(self, "asset", self._statusContext)
        self._record_controller.changed.connect(self._recordChanged)
        # 网络配置、psycopg2 冷导入和第一次查询都交给真正的后台任务。
        # 0ms 定时器让本控件先返回给主窗口，窗口可先完成一次绘制。
        QtCore.QTimer.singleShot(0, self._startInitialLoad)

    # ------------------------------------------------------------------ UI 搭建
    def build_ui(self):
        """纯代码搭建界面：左侧筛选、中间资产卡片、右侧 FBX/皮肤预览与动作库。"""
        root = QtWidgets.QVBoxLayout(self)
        root.setContentsMargins(2, 2, 2, 2)
        root.setSpacing(2)

        self.mainWindow_splitter = QtWidgets.QSplitter(QtCore.Qt.Horizontal)
        self.mainWindow_splitter.setObjectName("AssetMainSplitter")
        self.mainWindow_splitter.setHandleWidth(5)
        self.mainWindow_splitter.setChildrenCollapsible(False)
        root.addWidget(self.mainWindow_splitter, 1)

        # ---- 左栏 ----
        left = QtWidgets.QWidget()
        leftV = QtWidgets.QVBoxLayout(left)
        leftV.setContentsMargins(0, 0, 0, 0)
        leftV.setSpacing(2)
        projRow = QtWidgets.QHBoxLayout()
        projRow.addWidget(QtWidgets.QLabel(u"项目:"))
        self.project_comb = QtWidgets.QComboBox()
        self.project_comb.setMinimumWidth(50)
        projRow.addWidget(self.project_comb, 1)
        leftV.addLayout(projRow)
        self.type_listWgt = QtWidgets.QListWidget()
        self.type_listWgt.setSortingEnabled(False)
        self.type_listWgt.setSpacing(3)
        leftV.addWidget(self.type_listWgt, 1)
        self.mainWindow_splitter.addWidget(left)

        # ---- 中栏 ----
        mid = QtWidgets.QWidget()
        midV = QtWidgets.QVBoxLayout(mid)
        midV.setContentsMargins(0, 0, 0, 0)
        midV.setSpacing(3)
        tool = QtWidgets.QHBoxLayout()
        tool.setSpacing(2)

        self.back_bttn = self._toolBtn('back.png', u"后退")
        self.back_bttn.setEnabled(False)
        tool.addWidget(self.back_bttn)
        self.add_bttn = self._toolBtn('add.png', u"添加资产（Add Asset）")
        tool.addWidget(self.add_bttn)
        self.displayThumb_bttn = self._toolBtn('display_list.png', u"表单显示")
        tool.addWidget(self.displayThumb_bttn)

        self.itemSize_Slider = QtWidgets.QSlider(QtCore.Qt.Horizontal)
        self.itemSize_Slider.setRange(64, 400)
        self.itemSize_Slider.setValue(120)
        self.itemSize_Slider.setMaximumWidth(250)
        self.itemSize_Slider.setToolTip(u"缩放图标")
        tool.addWidget(self.itemSize_Slider)

        self.refresh_Bttn = self._toolBtn('refresh.png', u"刷新")
        tool.addWidget(self.refresh_Bttn)

        self.load_button = QtWidgets.QPushButton(u"加载资产")
        self.load_button.setMinimumHeight(27)
        self.load_button.setToolTip(u"加载当前选中资产的 UE 发布包及依赖")
        self.load_button.setStyleSheet(
            "QPushButton{background:#256f3a; font-weight:bold; padding:3px 12px;}"
            "QPushButton:hover{background:#2f8b49;}"
            "QPushButton:disabled{background:#454545; color:#888;}")
        self.load_button.setEnabled(False)
        tool.addWidget(self.load_button)

        self.sort_bttn = QtWidgets.QToolButton()
        self.sort_bttn.setIcon(QtGui.QIcon('%s/icon/sort.png' % self.scriptsPath))
        self.sort_bttn.setToolTip(u"排序")
        self.sort_bttn.setStyleSheet(_FLAT)
        tool.addWidget(self.sort_bttn)

        self.key_line = QtWidgets.QLineEdit()
        self.key_line.setClearButtonEnabled(True)
        self.key_line.setPlaceholderText(u"Search...")
        self.key_line.addAction(QtGui.QIcon('%s/icon/search.png' % self.scriptsPath),
                                QtWidgets.QLineEdit.LeadingPosition)
        tool.addWidget(self.key_line, 1)

        midV.addLayout(tool)
        self.main_listWgt = myWidget.MainQListWiget()
        self.main_listWgt.setUEPublishedStatusField(9, u"已完成")  # asset.ue_status
        # 关掉 Qt 按 item 文字(资产名)的自动排序，否则会覆盖排序菜单选择的自定义顺序(日期/状态等)
        self.main_listWgt.setSortingEnabled(False)
        self.asset_list_header = myWidget.AssetListHeader(self.main_listWgt)
        self.asset_list_header.setSortIndicator(*self._current_sort)
        self.asset_list_header.sectionClicked.connect(self._do_sort)
        self.asset_list_header.setVisible(self.isList)
        self.main_listWgt.setListHeader(self.asset_list_header)
        midV.addWidget(self.asset_list_header)
        midV.addWidget(self.main_listWgt, 1)
        self.mainWindow_splitter.addWidget(mid)

        # ---- 右栏：FBX/OpenGL 预览在第一次选中资产时才创建 ----
        right = QtWidgets.QWidget()
        rightV = QtWidgets.QVBoxLayout(right)
        rightV.setContentsMargins(0, 0, 0, 0)
        rightV.setSpacing(0)
        self.detail_splitter = QtWidgets.QSplitter(QtCore.Qt.Vertical)
        self.detail_splitter.setObjectName("AssetDetailsSplitter")
        self.detail_splitter.setHandleWidth(5)
        self.detail_splitter.setChildrenCollapsible(False)

        self._preview_host = QtWidgets.QWidget()
        self._preview_host_layout = QtWidgets.QVBoxLayout(self._preview_host)
        self._preview_host_layout.setContentsMargins(0, 0, 0, 0)
        self._preview_host_layout.setSpacing(0)
        self.preview_wgt = None
        self.action_wgt = None
        self._preview_placeholder = QtWidgets.QLabel(u"选择资产后加载 FBX 预览")
        self._preview_placeholder.setAlignment(QtCore.Qt.AlignCenter)
        self._preview_placeholder.setMinimumHeight(160)
        self._preview_placeholder.setStyleSheet(
            "background:#242528; color:#858585; border:1px solid #151515;")
        self._preview_host_layout.addWidget(self._preview_placeholder, 1)

        self._action_host = QtWidgets.QWidget()
        self._action_host_layout = QtWidgets.QVBoxLayout(self._action_host)
        self._action_host_layout.setContentsMargins(0, 0, 0, 0)
        self._action_host_layout.setSpacing(0)
        self._action_placeholder = QtWidgets.QLabel(u"选择资产后显示动作库")
        self._action_placeholder.setAlignment(QtCore.Qt.AlignCenter)
        self._action_placeholder.setStyleSheet(
            "background:#232427; color:#707070; border:1px solid #151515;")
        self._action_host_layout.addWidget(self._action_placeholder, 1)

        self.detail_splitter.addWidget(self._preview_host)
        self.detail_splitter.addWidget(self._action_host)
        self.detail_splitter.setStretchFactor(0, 3)
        self.detail_splitter.setStretchFactor(1, 2)
        self.detail_splitter.setSizes([340, 220])
        rightV.addWidget(self.detail_splitter, 1)
        self.mainWindow_splitter.addWidget(right)

        self.mainWindow_splitter.setSizes([120, 500, 350])
        self.mainWindow_splitter.setStretchFactor(0, 0)
        self.mainWindow_splitter.setStretchFactor(1, 1)
        self.mainWindow_splitter.setStretchFactor(2, 0)

        # ---- 底部状态栏 ----
        msgRow = QtWidgets.QHBoxLayout()
        msgRow.setSpacing(10)
        self.msg_icon_label = QtWidgets.QLabel()
        self.msg_icon_label.setFixedSize(15, 15)
        self.msg_icon_label.setScaledContents(True)
        msgRow.addWidget(self.msg_icon_label)
        self.msg_label = QtWidgets.QLabel()
        self.msg_label.setMaximumHeight(15)
        msgRow.addWidget(self.msg_label, 1)
        msgRow.addStretch(0)
        root.addLayout(msgRow)

        # ---- 信号连接 ----
        self.project_comb.currentIndexChanged.connect(self.projectChanged)
        self.type_listWgt.itemSelectionChanged.connect(self.typeChanged)
        self.back_bttn.clicked.connect(self.backToMainWgt)
        self.displayThumb_bttn.clicked.connect(self.viewThumbnailChange)
        self.itemSize_Slider.valueChanged.connect(self.itemSizeSliderChanged)
        self.itemSize_Slider.sliderReleased.connect(self.itemSizeSliderReleased)
        self.refresh_Bttn.clicked.connect(self.refresh_asset)
        self.load_button.clicked.connect(self.loadUEAsset)
        self.sort_bttn.clicked.connect(self.sort_asset_ui)
        self.key_line.returnPressed.connect(self.search_asset)
        self.main_listWgt.itemSelectionChanged.connect(self._updateLoadButton)
        self.main_listWgt.stateScanPriorityChanged.connect(self._prioritizeStateScans)
        self.main_listWgt.itemSelectionChanged.connect(self.listWidgetItemChanged)
        self.main_listWgt.setContextMenuPolicy(QtCore.Qt.CustomContextMenu)
        self.main_listWgt.customContextMenuRequested.connect(self.show_menu)
        self.main_listWgt.assetDropRequested.connect(self.placeImportedAsset)
        self.main_listWgt.setAssetDragResolver(ue_asset_service.resolve_local_card_drag)
        self.main_listWgt.assetDragRejected.connect(
            lambda text: self.infoMsg("warning", text))
        self.detail_splitter.splitterMoved.connect(
            lambda _position, _index: self.rememberSettings())
        self.mainWindow_splitter.splitterMoved.connect(
            lambda _position, _index: self.rememberSettings())

    def _toolBtn(self, icon_name, tip):
        """工具栏小按钮：25x25、扁平透明、22 图标。"""
        b = QtWidgets.QPushButton()
        b.setFixedSize(25, 25)
        b.setIconSize(QtCore.QSize(22, 22))
        b.setIcon(QtGui.QIcon('%s/icon/%s' % (self.scriptsPath, icon_name)))
        b.setToolTip(tip)
        b.setStyleSheet(_FLAT)
        return b

    def _ensurePreviewWidgets(self):
        """首次选中资产时才导入并创建 FBX/OpenGL 预览，避免阻塞首开窗口。"""
        if self.preview_wgt is not None and self.action_wgt is not None:
            return True
        try:
            from ..utils.fbxpreview.am_previewGLWidget import PreviewGLWidget
            from ..utils.fbxpreview.am_actionWidget import AssetActionWidget

            preview = PreviewGLWidget(isPlayer=False)
            preview.setMinimumHeight(160)
            preview.setSizePolicy(
                QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Expanding)
            action = AssetActionWidget()
            action.setSizePolicy(
                QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Expanding)
            action.actionActivated.connect(self.on_action_selected)
            action.loadActionRequested.connect(self.loadActionFile)
            action.importActionRequested.connect(self.importActionFile)
            action.loadActionsRequested.connect(self.loadActionFiles)
            action.importActionsRequested.connect(self.importActionFiles)
            action.actionFilesDropped.connect(self.dropActionFiles)
            action.setLoadBusy(self._action_batch.active or self._copy_thread is not None)

            if self._preview_placeholder is not None:
                self._preview_host_layout.removeWidget(self._preview_placeholder)
                self._preview_placeholder.deleteLater()
                self._preview_placeholder = None
            if self._action_placeholder is not None:
                self._action_host_layout.removeWidget(self._action_placeholder)
                self._action_placeholder.deleteLater()
                self._action_placeholder = None
            self._preview_host_layout.addWidget(preview, 1)
            self._action_host_layout.addWidget(action, 1)
            self.preview_wgt = preview
            self.action_wgt = action
            return True
        except Exception as exc:
            self.infoMsg("error", u"FBX 预览器加载失败：{0}".format(exc))
            return False

    # ------------------------------------------------------------------ 数据/逻辑
    def rememberSettings(self):
        settings = QtCore.QSettings('AssetsUE', 'AssetsUESettings')
        settings.setValue('isList', self.isList)
        settings.setValue('thumbSize', self.itemSize_Slider.value())
        settings.setValue('project', self.project_comb.currentIndex())
        settings.setValue('typ', self.type_listWgt.currentRow())
        settings.setValue('detailSplitterSizes', self.detail_splitter.sizes())
        settings.setValue('mainSplitterSizes', self.mainWindow_splitter.sizes())

    def readSettings(self):
        settings = QtCore.QSettings('AssetsUE', 'AssetsUESettings')
        isList = settings.value('isList')
        thumbSize = settings.value('thumbSize')
        project = settings.value('project')
        typ = settings.value('typ')
        splitter_sizes = settings.value('detailSplitterSizes')
        main_splitter_sizes = settings.value('mainSplitterSizes')

        if isList is not None:
            if isList == 'true':
                self.isList = True
            else:
                self.isList = False

        if isinstance(splitter_sizes, (list, tuple)) and len(splitter_sizes) == 2:
            try:
                sizes = [max(1, int(value)) for value in splitter_sizes]
                self.detail_splitter.setSizes(sizes)
            except (TypeError, ValueError):
                pass
        if isinstance(main_splitter_sizes, (list, tuple)) and len(main_splitter_sizes) == 3:
            try:
                sizes = [max(1, int(value)) for value in main_splitter_sizes]
                self.mainWindow_splitter.setSizes(sizes)
            except (TypeError, ValueError):
                pass

        return thumbSize, project, typ

    def _startInitialLoad(self):
        """读取本机 UI 偏好后，把网络配置和首次数据库查询交给后台线程。"""
        thumbSize, project, typ = self.readSettings()
        if thumbSize is not None:
            try:
                self.itemSize_Slider.setValue(int(thumbSize))
            except (TypeError, ValueError):
                pass
        self.infoMsg("info", u"正在后台读取项目配置和资产数据…")
        task = _StartupTask(
            self.user, self.password, self.isSQL, project, typ)
        task.signals.loaded.connect(self._applyInitialLoad)
        task.signals.failed.connect(self._initialLoadFailed)
        self._startup_task = task
        self._data_pool.start(task)

    def _populateFilters(self, settings, project_index=0, type_index=0):
        """只在 UI 主线程中更新项目和类型控件。"""
        self.project_comb.blockSignals(True)
        self.type_listWgt.blockSignals(True)
        try:
            self.project_comb.clear()
            self.type_listWgt.clear()
            self.project_comb.addItems([str(value) for value in settings.get('DataBase', [])])
            for value in settings.get('type', []):
                item = QtWidgets.QListWidgetItem(str(value))
                icon = QtGui.QIcon()
                pixmap = myWidget.Pixmap('%s/icon/folder.svg' % self.scriptsPath)
                pixmap.setColor(QtGui.QColor("#b3b3b3"))
                icon.addPixmap(pixmap, QtGui.QIcon.Normal, QtGui.QIcon.Off)
                item.setIcon(icon)
                self.type_listWgt.addItem(item)
            if self.project_comb.count():
                self.project_comb.setCurrentIndex(max(0, int(project_index)))
            if self.type_listWgt.count():
                self.type_listWgt.setCurrentRow(max(0, int(type_index)))
        finally:
            self.project_comb.blockSignals(False)
            self.type_listWgt.blockSignals(False)

    def _applyInitialLoad(self, payload):
        self._startup_task = None
        self._populateFilters(
            payload.get("settings") or {},
            payload.get("project_index", 0),
            payload.get("type_index", 0),
        )
        self.listWidgetAddItems(payload.get("rows") or [])

    def _initialLoadFailed(self, error):
        self._startup_task = None
        self.infoMsg("error", u"资产数据加载失败：{0}".format(error))
        try:
            unreal.log_warning(u"AssetsManager 首次数据加载失败：{0}".format(error))
        except Exception:
            pass

    def firstView(self):
        """兼容旧调用；新版启动流程使用 _startInitialLoad 后台加载。"""
        thumbSize, project, typ = self.readSettings()
        if thumbSize is not None:
            self.itemSize_Slider.setValue(int(thumbSize))
        self._populateFilters(commonSetting(), project or 0, typ or 0)

    def update_project(self):
        self.project_comb.addItems(commonSetting()['DataBase'])

    def update_type(self):
        """
        设置type显示
        """
        for i in commonSetting()['type']:
            item = QtWidgets.QListWidgetItem()
            item.setText(str(i))
            icon = QtGui.QIcon()
            pixmap = myWidget.Pixmap('%s/icon/folder.svg' % self.scriptsPath)
            pixmap.setColor(QtGui.QColor("#b3b3b3"))
            icon.addPixmap(pixmap, QtGui.QIcon.Normal, QtGui.QIcon.Off)
            item.setIcon(icon)
            self.type_listWgt.addItem(item)

    def projectChanged(self):
        self.rememberSettings()
        self._requestAssetData()

    def typeChanged(self):
        self.rememberSettings()
        self._requestAssetData()

    def openDir(self, dir_path):
        """
        打开资产文件夹
        """
        return open_source_folder(self, dir_path)

    def get_viewThumbnail_bttn(self):
        """
        displayThumb_bttn  的初显示状态
        """
        if self.isList:
            self.displayThumb_bttn.setIcon(QtGui.QIcon('%s/icon/display_icon.png' % self.scriptsPath))
            self.displayThumb_bttn.setToolTip("缩略图显示")
        else:
            self.displayThumb_bttn.setIcon(QtGui.QIcon('%s/icon/display_list.png' % self.scriptsPath))
            self.displayThumb_bttn.setToolTip("表单显示")

    def backToMainWgt(self):
        """返回主面板"""
        if self.preview_wgt is not None:
            self.preview_wgt.clear()
        self.update_asset()

    def viewThumbnailChange(self):
        """ 切换  缩略图/表单  显示 """
        if self.isList:
            self.displayThumb_bttn.setIcon(QtGui.QIcon('%s/icon/display_list.png' % self.scriptsPath))
            self.displayThumb_bttn.setToolTip("表单显示")
            self.isList = False
            self.main_listWgt.setIsList(self.isList)
            self.main_listWgt.setIconMode()
            self.asset_list_header.hide()
        else:
            self.displayThumb_bttn.setIcon(QtGui.QIcon('%s/icon/display_icon.png' % self.scriptsPath))
            self.displayThumb_bttn.setToolTip("缩略图显示")
            self.isList = True
            self.main_listWgt.setIsList(self.isList)
            self.main_listWgt.setListMode()
            self.asset_list_header.show()
        self.update_asset()
        self.rememberSettings()

    def itemSizeSliderChanged(self):
        """ 设置item尺寸 """
        itemSize = self.itemSize_Slider.value()
        if self.isList:
            pass
        else:
            # 关键：主列表是自绘 delegate，图标区尺寸取自 itemSize()(_itemSize)；只改 iconSize/gridSize
            # 只会让网格单元(间隙)变大而图标不变，必须同步更新 _itemSize，delegate 的 iconRect 高度才随之变大。
            self.main_listWgt.setItemSize(itemSize)
            self.main_listWgt.setIconSize(QtCore.QSize(itemSize, itemSize))
            self.main_listWgt.setGridSize(QtCore.QSize(
                itemSize + self.main_listWgt.DEF_SPACING,
                itemSize + self.main_listWgt.DEF_SPACING + self.main_listWgt.textAreaHeight()))

    def itemSizeSliderReleased(self):
        self.rememberSettings()

    def update_asset(self):
        """用内存中的查询结果重建列表；该调用来自 UI 线程，无需伪 QThread。"""
        self.listWidgetAddItems()

    def refresh_asset(self):
        self._invalidateUEStateCache()
        self.scanUEAssetStates()
        self._requestAssetData()

    def sort_asset_ui(self):
        """ 资产排序菜单：按列排序，同一项再次点击切换升/降序 """
        menu = QtWidgets.QMenu(self)
        current_column, reverse = self._current_sort
        sort_icon = QtGui.QIcon('%s/icon/%s' % (
            self.scriptsPath, 'sort_down.png' if reverse else 'sort_up.png'))
        sort_columns = [
            (u'按日期排序', 0),
            (u'按资产名排序', 1),
            (u'按中文名排序', 2),
            (u'按模型制作排序', 3),
            (u'按模型状态排序', 4),
            (u'按绑定制作排序', 5),
            (u'按绑定状态排序', 6),
            (u'按UE状态排序', 7),
            (u'按UE制作排序', 8),
            (u'按备注排序', 9),
        ]
        for name, column in sort_columns:
            act = QtGui.QAction(name, self)
            if column == current_column:
                act.setIcon(sort_icon)
                act.setIconVisibleInMenu(True)
            act.triggered.connect(lambda checked=False, col=column: self._do_sort(col))
            menu.addAction(act)
        menu.exec_(self.sort_bttn.mapToGlobal(self.sort_bttn.rect().bottomLeft()))

    def _do_sort(self, column):
        """
        更新当前排序状态并重排列表：同一列再次点击 -> 反向；换列 -> 默认升序。
        column: 0=日期 1=资产名 2=中文名 3=模型制作 4=模型状态
                5=绑定制作 6=绑定状态 7=UE状态 8=UE制作 9=备注
        """
        cur_col, cur_reverse = self._current_sort
        reverse = (not cur_reverse) if column == cur_col else False
        self._current_sort = (column, reverse)
        self.asset_list_header.setSortIndicator(column, reverse)
        self.listWidgetAddItems()  # 用现有数据按新排序状态重排重填(保留当前搜索过滤)

    def _sort_data(self, data):
        """ 按当前排序状态 self._current_sort 对数据列表就地排序。 """
        column, reverse = self._current_sort
        data_index = myWidget.MainQListWiget.LIST_FIELD_INDICES[column]

        def sort_key(item_data):
            try:
                value = item_data[data_index] if len(item_data) > data_index else None
            except (IndexError, TypeError):
                value = None
            if column == 0:  # 日期列统一按整数比较（空值当 0），避免 int/str 混排报错
                try:
                    return int(value)
                except (ValueError, TypeError):
                    return 0
            return "" if value is None else str(value).lower()

        data.sort(key=sort_key, reverse=reverse)
        return data

    def search_asset(self):
        """ 搜索：按关键字过滤当前数据重填 """
        trace = search_diagnostics.SearchTrace(
            self.key_line.text(), len(self.main_listWgt.items() or []), self.main_listWgt.count())
        try:
            self.listWidgetAddItems(_trace=trace)
        except Exception:
            trace.finish()
            raise
        trace.finish_after_events(self)

    def getItemsFromSQL(self):
        _type, _project, path = self.getTypeAndProject()
        if self.isSQL:
            return self.get_database(_project, _type)

    def get_database(self, _project, _type):
        """兼容旧调用的同步查询；交互界面统一走 _requestAssetData 后台查询。"""
        try:
            return _fetch_database(
                self.user, self.password, _project, _type)
        except Exception as e:
            print(e)
            return []

    def _requestAssetData(self):
        """后台刷新当前项目/类型；generation 防止慢查询覆盖较新的选择。"""
        self._status_editor.setLoading()
        asset_type, project, _path = self.getTypeAndProject()
        if not self.isSQL or not project or not asset_type:
            self.listWidgetAddItems([])
            return
        self._query_generation += 1
        generation = self._query_generation
        self.infoMsg("info", u"正在后台读取 {0} / {1}…".format(project, asset_type))
        task = _QueryTask(
            generation, self.user, self.password, project, asset_type)
        task.signals.loaded.connect(self._assetDataLoaded)
        task.signals.failed.connect(self._assetDataFailed)
        self._query_tasks[generation] = task
        self._data_pool.start(task)

    def _assetDataLoaded(self, generation, rows):
        self._query_tasks.pop(generation, None)
        if generation != self._query_generation:
            return
        self.listWidgetAddItems(rows or [])

    def _assetDataFailed(self, generation, error):
        self._query_tasks.pop(generation, None)
        if generation != self._query_generation:
            return
        self.infoMsg("error", u"资产数据读取失败：{0}".format(error))
        try:
            unreal.log_warning(u"AssetsManager 数据读取失败：{0}".format(error))
        except Exception:
            pass

    def _statusContext(self):
        current_type = self.type_listWgt.currentItem()
        return (str(self.project_comb.currentText()),
                str(current_type.text()) if current_type is not None else "")

    def _recordChanged(self, result):
        if (result["project"], result["type"]) != self._statusContext():
            return
        if self._status_editor.loading or self._status_editor.context != self._statusContext():
            self._requestAssetData()
            return
        # Invalidate older reads so a slow pre-deletion query cannot restore this card.
        self._query_generation += 1
        self._invalidateUEStateCache()
        self.listWidgetAddItems(asset_crud_ui.apply_to_rows(self.main_listWgt.items(), result))

    def _statusSaved(self, request):
        if request[3] == 9 and request[:2] == self._statusContext():
            self.scanUEAssetStates()
        if (request[3] == 2 and request[:2] == self._statusContext()
                and request[:2] == self._status_editor.context
                and self.preview_wgt is not None):
            selected = self.main_listWgt.currentItem()
            if selected is not None and str(selected.itemData()[1]) == request[2]:
                self.preview_wgt.setTitle(request[2], request[4])
        # A read started before COMMIT must not restore the old field value.
        if (request[:2] == self._statusContext()
                and self._query_generation in self._query_tasks):
            self._requestAssetData()

    def listWidgetAddItems(self, new_dict=None, _trace=None):
        """
        设置主面板FBX显示
        """
        start_time = time.perf_counter()
        mark = _trace.mark if _trace is not None else lambda _phase: None
        mark("clear_list")
        self.main_listWgt.clear()
        mark("clear_preview")
        if self.preview_wgt is not None:
            self.preview_wgt.clear()
        keyWords = self.key_line.text()

        mark("sort_data")
        if new_dict is not None:
            self.main_listWgt.setItems(new_dict)
            self._status_editor.setContext(*self._statusContext())
        # 按当前排序状态排序数据（默认日期降序，最新在前），每次加载都生效
        _data = list(self.main_listWgt.items() or [])
        if _data:
            self._sort_data(_data)
            self.main_listWgt.setItems(_data)
        self.main_listWgt.setIsList(self.isList)
        self.main_listWgt.setItemSize(self.itemSize_Slider.value())
        mark("build_filtered_cards")
        self.main_listWgt.addItems(keyWords)
        mark("layout")
        self.main_listWgt.setMode()
        self.asset_list_header.setVisible(self.isList)
        self.asset_list_header.setSortIndicator(*self._current_sort)
        end_time = time.perf_counter()
        self.infoMsg("info", "%s items" % (self.main_listWgt.count()) +
                     '   Cost :  %.2f' % (end_time - start_time) + ' sec')
        mark("schedule_state_checks")
        self.scanUEAssetStates()
        mark("rebuild_complete")

    @staticmethod
    def _hasUELoadableStatus(item):
        """Loading can use a work-in-progress package; the badge means completed."""
        if item is None:
            return False
        try:
            return item.itemData()[9] in (u"制作中", u"已完成")
        except (IndexError, KeyError, TypeError):
            return False

    def _canLoadUEAsset(self, item):
        return (self._hasUELoadableStatus(item) and item.ueSourceAvailability() is True
                and self._copy_thread is None and not self._load_check.isRunning()
                and not self._action_batch.active)

    def _updateLoadButton(self):
        item = self.main_listWgt.currentItem()
        if item is not None and not item.isSelected():
            item = None
        self.load_button.setEnabled(self._canLoadUEAsset(item))

    def listWidgetItemChanged(self):
        """ 改变item触发：把选中资产喂给 FBX 三维预览 + 动作库 """
        currentSelected = self.main_listWgt.selectedItems()
        if currentSelected:
            if not self._ensurePreviewWidgets():
                return
            item_data = currentSelected[0].itemData()
            icon = item_data[7]
            '''喂给 FBX 预览：必须先 setTitle（GL 据 name 由 /Icon/→/FBX/ 推绑定文件），再 setPreviewPixmap'''
            self.preview_wgt.clear()
            self.preview_wgt.setTitle(item_data[1], item_data[2])
            self.preview_wgt.setPreviewPixmap(icon)
            '''列出该资产 Action 目录下的动作（递归），点击后 on_action_selected 套播'''
            self.action_wgt.setAsset(self.preview_wgt.deriveFbxPath(icon))
        else:
            if self.preview_wgt is not None:
                self.preview_wgt.clear()
            if self.action_wgt is not None:
                self.action_wgt.clear()

    def on_action_selected(self, action_path):
        """动作库选中：把该动作套到当前预览的绑定文件上循环播放；空路径回静态预览。"""
        if self.preview_wgt is not None:
            self.preview_wgt.playAction(action_path)

    def show_menu(self, point):
        """
        设置主面板右键菜单：FBX 导入与 UE 包加载并存。
        """
        currentItem = self.main_listWgt.itemAt(point)
        if currentItem is None:
            return
        self.main_listWgt.setCurrentItem(currentItem)
        self.show_item_menu(currentItem)

    def show_item_menu(self, currentItem):
        """Keep menu actions attached to the actual card in a mixed library."""
        menu = QtWidgets.QMenu(self.main_listWgt)
        show_action = QtGui.QAction(u'打开资产文件夹', self)
        show_action.setIcon(QtGui.QIcon("{}/icon/folder_white.png".format(self.scriptsPath)))
        show_ue_action = QtGui.QAction(u'打开 UE 发布目录', self)
        load_action = QtGui.QAction(u'加载资产', self)
        load_action.setEnabled(self._canLoadUEAsset(currentItem))
        load_action.setToolTip(currentItem.ueSourceMessage())
        imp_action = QtGui.QAction(u'导入 FBX', self)
        locate_action = QtGui.QAction(u'在内容浏览器中定位', self)
        local_object_path = ue_asset_service.resolve_local_card_browser_asset(currentItem)
        locate_action.setEnabled(bool(local_object_path))
        locate_action.setToolTip(local_object_path or u"当前工程中未找到该资产")
        menu.addAction(show_action)
        menu.addAction(show_ue_action)
        thumbnail_update.add_menu_action(menu, self, currentItem)
        menu.addSeparator()
        menu.addAction(load_action)
        menu.addAction(locate_action)
        menu.addSeparator()
        menu.addAction(imp_action)
        menu.addSeparator()
        self._record_controller.addDeleteAction(menu, currentItem)
        asset_root = ue_asset_service.asset_root_from_item_data(currentItem.itemData())
        show_action.triggered.connect(partial(self.openDir, asset_root))
        show_ue_action.triggered.connect(partial(self.openDir, os.path.join(asset_root, "UE")))
        load_action.triggered.connect(partial(self.loadUEAsset, currentItem))
        locate_action.triggered.connect(partial(self.locateUEAsset, currentItem))
        imp_action.triggered.connect(self.importFile)
        menu.exec_(QtGui.QCursor.pos())

    # ---------------------------------------------------------- UE 最终资产包
    def _findItemByKey(self, key):
        for index in range(self.main_listWgt.count()):
            item = self.main_listWgt.item(index)
            try:
                if self._itemKey(item) == str(key):
                    return item
            except (IndexError, TypeError, RuntimeError):
                pass
        return None

    def _itemKey(self, item):
        return str(item.itemData()[7])

    @staticmethod
    def _sourceCacheKey(root):
        return os.path.normcase(os.path.abspath(os.path.normpath(str(root or ""))))

    def _invalidateUEStateCache(self):
        """刷新时丢弃旧结果；旧 worker 完成当前 I/O 后再启动下一批。"""
        self._state_generation += 1
        self._state_cache.clear()
        self._state_pending.clear()
        self._state_requests.clear()
        for _thread, worker in list(self._state_jobs):
            try:
                worker.cancel()
            except RuntimeError:
                pass

    def scanUEAssetStates(self):
        """重建卡片映射并复用缓存；仅为未检查的源路径排队后台扫描。"""
        if self._state_closed:
            return
        self._state_items = {}
        self._state_item_keys = {}
        for index in range(self.main_listWgt.count()):
            item = self.main_listWgt.item(index)
            root = ue_asset_service.asset_root_from_item_data(item.itemData())
            key = self._sourceCacheKey(root)
            if not self._hasUELoadableStatus(item):
                self._state_cache.pop(key, None)
                self._setItemUEPlan(item, ue_asset_service.unpublished_asset_state(root))
                continue
            self._state_item_keys[id(item)] = key
            self._state_items.setdefault(key, []).append(item)
        if not self._state_items:
            self._state_pending.clear()
            self._state_requests.clear()
            self._prioritizeStateScans()
            self._updateLoadButton()
            return
        try:
            target_content = ue_asset_service.project_content_dir()
        except Exception as exc:
            for items in self._state_items.values():
                for item in items:
                    item.setUESourceAvailability(None, u"暂时无法检查 UE 发布文件")
                    item.setUEState("error", str(exc), {})
            self._updateLoadButton()
            self.infoMsg("error", str(exc))
            return
        target_content = self._sourceCacheKey(target_content)
        if target_content != self._state_target:
            self._invalidateUEStateCache()
            self._state_target = target_content
        # 筛选后移除未开跑的旧任务，不再让未显示的资产占住检查队列。
        self._state_requests = {}
        self._state_pending.intersection_update(self._state_items)
        for key, items in self._state_items.items():
            plan = self._state_cache.get(key)
            if self._copy_plan and self._sourceCacheKey(self._copy_plan.get("asset_root")) == key:
                plan = self._copy_plan
                self._state_cache[key] = dict(plan)
            for item in items:
                if plan is not None:
                    self._setItemUEPlan(item, plan)
                else:
                    item.setUESourceAvailability(None, u"正在检查服务器 UE 发布文件…")
                    item.setUEState("scanning", u"正在检查 UE 发布资产…", {})
            if plan is None:
                self._state_pending.add(key)
                self._state_requests[key] = (
                    ue_asset_service.asset_root_from_item_data(items[0].itemData()))
        self._updateLoadButton()
        self._prioritizeStateScans()

    def _prioritizeStateScans(self):
        if self._state_closed:
            return
        ordered = {}
        priority = (self.main_listWgt.stateScanPriorityItems(include_remaining=False)
                    if self._state_requests else [])
        for item in priority:
            key = self._state_item_keys.get(id(item))
            if key in self._state_requests:
                ordered[key] = self._state_requests[key]
        ordered.update(self._state_requests)
        self._state_requests = ordered
        for _thread, worker in self._state_jobs:
            worker.replace_requests(self._state_generation, list(ordered.items()))
        self._startNextStateScan()

    def _startNextStateScan(self):
        # 单窗口仅一批 NAS 扫描，worker 在每项完成后读取可实时重排的队列。
        if self._state_closed or self._state_jobs or not self._state_requests:
            return
        requests = list(self._state_requests.items())
        thread = QtCore.QThread()
        worker = ue_asset_service.AssetStateWorker(
            self._state_generation, requests, self._state_target, max_pending_results=8)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.itemScanned.connect(self._applyUEState, QtCore.Qt.QueuedConnection)
        worker.finished.connect(thread.quit)
        worker.finished.connect(worker.deleteLater)
        thread.finished.connect(thread.deleteLater)
        thread.finished.connect(self._releaseStateJob)
        self._state_jobs.append((thread, worker))
        thread.start()

    def _releaseStateJob(self):
        finished_thread = self.sender()
        self._state_jobs = [job for job in self._state_jobs if job[0] is not finished_thread]
        QtCore.QTimer.singleShot(0, self._startNextStateScan)

    def _setItemUEPlan(self, item, plan):
        item.setUESourceAvailability(
            plan.get("source_available"), plan.get("source_message"),
            ue_directory_exists=plan.get("ue_directory_exists"))
        item.setUEState(plan.get("state"), plan.get("message"), plan)
        if plan.get("state") == "importing":
            item.setUEProgress(plan.get("progress", 0), plan.get("message"))
        self._updateLoadButton()

    def _rememberUEPlan(self, plan, supersede_scan=False):
        key = self._sourceCacheKey(plan.get("asset_root"))
        if supersede_scan:
            # 主动加载的检查比正在进行的后台扫描更新，后者不能覆盖它。
            self._state_pending.discard(key)
            self._state_requests.pop(key, None)
            self._prioritizeStateScans()
        self._state_cache[key] = dict(plan)
        for item in self._state_items.get(key, []):
            self._setItemUEPlan(item, plan)

    @QtCore.Slot(int, str, object)
    def _applyUEState(self, generation, key, plan):
        for _thread, worker in self._state_jobs:
            worker.acknowledge_result(generation, key)
        if generation != self._state_generation or key not in self._state_pending:
            return
        self._state_pending.discard(key)
        self._state_requests.pop(key, None)
        # Automatic checks report filesystem state only. Resolving an Actor
        # Blueprint can load/compile packages on UE's game thread; defer it to
        # an explicit drag, locate or load operation.
        self._rememberUEPlan(plan)

    def _chooseConflictFiles(self, plan):
        # 仅在出现冲突时导入，共用场景页的弹窗及覆盖/保留规则。
        from .sceneTools import choose_ue_conflict_files
        return choose_ue_conflict_files(self, plan)

    def loadUEAsset(self, item=None):
        """复制选中资产 UE 发布包；现有同名不同内容文件绝不自动覆盖。"""
        if isinstance(item, bool):  # QPushButton.clicked(bool)
            item = None
        item = item or self.main_listWgt.currentItem()
        if item is None:
            self.infoMsg("warning", u"请先选择一张资产卡片")
            return
        if self._copy_thread is not None or self._load_check.isRunning() or self._action_batch.active:
            self.infoMsg("warning", u"已有资产正在检查或加载，请等待当前任务完成")
            return
        asset_root = ue_asset_service.asset_root_from_item_data(item.itemData())
        try:
            target = ue_asset_service.project_content_dir()
            key = self._itemKey(item)
            self._load_check.start(key, asset_root, target)
        except Exception as exc:
            self.infoMsg("error", str(exc))
            return
        # An older automatic result must not overwrite this explicit check.
        source_key = self._sourceCacheKey(asset_root)
        self._state_pending.discard(source_key)
        self._state_requests.pop(source_key, None)
        self._prioritizeStateScans()
        self._updateLoadButton()
        if self.action_wgt is not None:
            self.action_wgt.setLoadBusy(True)
        self.infoMsg("info", u"正在后台检查 UE 发布文件：{0}".format(item.name()))

    @QtCore.Slot(str, object)
    def _onLoadChecked(self, key, plan):
        if self._state_closed:
            return
        item = self._findItemByKey(key)
        self._updateLoadButton()
        if self.action_wgt is not None:
            self.action_wgt.setLoadBusy(False)
        self._rememberUEPlan(plan, supersede_scan=True)
        if item is not None:
            self._setItemUEPlan(item, plan)
        if plan.get("state") == "error":
            self.infoMsg("error", plan.get("message"))
            return
        # ``files`` 可能只有 .uexp/.ubulk 等 sidecar；没有 .uasset/.umap
        # 仍然不是一个可加载的 UE 包，不能把孤立 sidecar 复制进工程。
        if not plan.get("files") or not plan.get("package_object_paths"):
            message = plan.get("message") or u"没有找到该资产的 UE 发布文件"
            if item is not None:
                item.setUEState("missing", message, plan)
            self.infoMsg("warning", message)
            self._showMissingUEPackageDialog(plan, message)
            return
        if plan.get("different_files"):
            if item is not None:
                item.setUEState(plan.get("state"), plan.get("message"), plan)
            self.infoMsg("warning", plan.get("message"))
            if not self._chooseConflictFiles(plan):
                return
            if self._state_closed:
                return
        if plan.get("state") == "ready":
            self._registerLoadedPlan(item, plan)
            return

        for warning in ue_asset_service.prepare_plan_overwrites(plan):
            self.infoMsg("warning", warning)
        if plan.get("overwrite_cancelled"):
            return
        self._copy_item_key = key
        self._copy_plan = dict(plan)
        self._onCopyProgress(0, u"准备加载 UE 最终资产")
        thread = QtCore.QThread()
        worker = ue_asset_service.AssetCopyWorker(plan)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.progress.connect(self._onCopyProgress)
        worker.finished.connect(self._onCopyFinished)
        worker.failed.connect(self._onCopyFailed)
        worker.finished.connect(thread.quit)
        worker.failed.connect(thread.quit)
        worker.finished.connect(worker.deleteLater)
        worker.failed.connect(worker.deleteLater)
        thread.finished.connect(thread.deleteLater)
        thread.finished.connect(self._onCopyThreadFinished)
        self._copy_thread = thread
        self._copy_worker = worker
        self._updateLoadButton()
        if self.action_wgt is not None:
            self.action_wgt.setLoadBusy(True)
        thread.start()

    def _showMissingUEPackageDialog(self, plan, message):
        """用户主动点击【加载资产】但发布包不可用时给出模态提醒。"""
        asset_root = os.path.normpath(str((plan or {}).get("asset_root") or ""))
        release_root = os.path.join(asset_root, "UE") if asset_root else ""
        box = QtWidgets.QMessageBox(self)
        box.setIcon(QtWidgets.QMessageBox.Warning)
        box.setWindowTitle(u"加载资产失败")
        box.setText(str(message or u"没有找到可加载的 UE 发布资产"))
        detail = (
            u"请确认资产的 UE 发布目录中至少包含一个完整的 .uasset 或 .umap 主包。\n"
            u"只有 .uexp、.ubulk 或 .uptnl 等附属文件不能单独加载。"
        )
        if release_root:
            detail += u"\n\n检查路径：{0}".format(release_root)
        box.setInformativeText(detail)
        box.setStandardButtons(QtWidgets.QMessageBox.Ok)
        box.setDefaultButton(QtWidgets.QMessageBox.Ok)
        box.setEscapeButton(QtWidgets.QMessageBox.Ok)
        box.exec()

    def _onCopyProgress(self, percent, name):
        if self._state_closed:
            return
        message = u"正在加载：{0}".format(name)
        if self._copy_plan is not None:
            self._copy_plan.update(state="importing", progress=percent, message=message)
            self._rememberUEPlan(self._copy_plan, supersede_scan=True)
        key = self._copy_item_key
        item = self._findItemByKey(key)
        if item is not None:
            item.setUEProgress(percent, message)
        self.infoMsg("info", u"加载资产 {0}%：{1}".format(percent, name))

    def _onCopyFinished(self, plan):
        if self._state_closed:
            return
        key = self._copy_item_key
        item = self._findItemByKey(key)
        self._registerLoadedPlan(item, plan)

    def _registerLoadedPlan(self, item, plan):
        try:
            if item is not None:
                item.setUEProgress(100, u"正在刷新 UE Asset Registry…")
            plan = ue_asset_service.refresh_asset_registry(plan)
            self._rememberUEPlan(plan, supersede_scan=True)
            if self._copy_plan is not None:
                self._copy_plan = dict(plan)
            if item is not None:
                self._setItemUEPlan(item, plan)
            if plan.get("state") == "ready":
                self.infoMsg("info", plan.get("message"))
            elif plan.get("state") in ("partial", "conflict", "missing"):
                self.infoMsg("warning", plan.get("message"))
            else:
                self.infoMsg("error", plan.get("message"))
            if plan.get("state") in ("ready", "partial", "conflict"):
                located, object_path = (
                    ue_asset_service.sync_plan_to_content_browser(plan))
                if located:
                    self.infoMsg(
                        "info", u"加载完成，已在内容浏览器中定位：{0}".format(
                            object_path))
                else:
                    self.infoMsg(
                        "warning", u"加载完成，但没有找到可在内容浏览器中定位的资产")
        except Exception as exc:
            plan = dict(plan, state="error", message=str(exc))
            self._rememberUEPlan(plan, supersede_scan=True)
            if self._copy_plan is not None:
                self._copy_plan = dict(plan)
            if item is not None:
                self._setItemUEPlan(item, plan)
            self.infoMsg("error", u"UE 注册资产失败：{0}".format(exc))

    def _onCopyFailed(self, message):
        if self._state_closed:
            return
        key = self._copy_item_key
        item = self._findItemByKey(key)
        state = "conflict" if (u"同名不同" in message or u"目标文件" in message) else "error"
        if self._copy_plan is not None:
            self._copy_plan.update(state=state, message=message)
            self._rememberUEPlan(self._copy_plan, supersede_scan=True)
        if item is not None:
            item.setUEState(state, message)
        self.infoMsg("error", message)

    def _onCopyThreadFinished(self):
        self._copy_thread = None
        self._copy_worker = None
        self._copy_item_key = ""
        self._copy_plan = None
        self._updateLoadButton()
        if self.action_wgt is not None:
            self.action_wgt.setLoadBusy(self._action_batch.active)
        if self._action_batch.active:
            self._finishActionBatchItem()
        elif self._action_load_message:
            self._showActionLoadComplete()

    def locateUEAsset(self, item=None):
        item = item or self.main_listWgt.currentItem()
        object_path = ue_asset_service.resolve_local_card_browser_asset(item)
        if not object_path:
            self.infoMsg("warning", u"当前工程中未找到该资产，请先加载资产")
            return
        if not ue_asset_service.sync_to_content_browser(object_path):
            self.infoMsg("warning", u"内容浏览器无法定位该资产")

    def placeImportedAsset(self, payload):
        object_path = (payload or {}).get("object_path", "")
        screen_position = None
        if "screen_x" in (payload or {}) and "screen_y" in (payload or {}):
            screen_position = (payload["screen_x"], payload["screen_y"])
        success, error = ue_asset_service.place_asset_at_cursor(
            object_path, screen_position=screen_position)
        if success:
            self.infoMsg("info", u"已放入关卡：{0}".format(object_path))
        else:
            self.infoMsg("warning", error or u"资产未能放入当前关卡")

    def shutdownThreads(self):
        """主窗口关闭前取消本页 I/O 任务，避免销毁仍在运行的 QThread。"""
        self._status_editor.shutdown()
        self._record_controller.shutdown()
        self._state_closed = True
        if self.preview_wgt is not None:
            self.preview_wgt.shutdown()
        if self.action_wgt is not None:
            self.action_wgt.shutdown()
        self._action_load_message = ""
        self._action_batch.cancel()
        self._load_check.cancel()
        self._state_requests.clear()
        self._state_pending.clear()
        self._query_generation += 1
        self._query_tasks.clear()
        self._startup_task = None
        self._state_generation += 1
        jobs = list(self._state_jobs)
        for thread, worker in jobs:
            worker.cancel()
            thread.requestInterruption()
            thread.quit()
        if self._copy_worker is not None:
            self._copy_worker.cancel()
        if self._copy_thread is not None:
            self._copy_thread.requestInterruption()
            self._copy_thread.quit()
        # Never wait for network I/O on UE's main thread. Keep unfinished
        # jobs alive at module scope until their normal finished signal.
        remaining = list(jobs)
        if self._copy_thread is not None and self._copy_worker is not None:
            remaining.append((self._copy_thread, self._copy_worker))
        for job in remaining:
            thread, worker = job
            try:
                running = thread.isRunning()
            except RuntimeError:
                running = False
            if running and job not in _DRAINING_THREAD_JOBS:
                _DRAINING_THREAD_JOBS.append(job)
                thread.finished.connect(partial(_releaseDrainingJob, job))

    def getTypeAndProject(self):
        project = self.project_comb.currentText()
        currentType = self.type_listWgt.selectedItems()
        if not currentType:
            type = 'Default'
            path = None
        else:
            type = str(currentType[0].text())
            path = '%s/%s/Assets/%s' % (commonSetting()['rootPath'], project, type)
        return type, project, path

    def getCurrentData(self):
        currentSelected = self.main_listWgt.selectedItems()
        currentProject = str(self.project_comb.currentText())
        currentType = self.type_listWgt.selectedItems()[0].text()

        return currentSelected, currentProject, currentType

    def importAniFBX(self, animation_mesh_fbx, skeleton_path, animations_folder):
        """
        导入动画到指定的骨架网格体
        """
        AF = assetFunctions.AssetFunctions()
        from ue_qt_host import suspend_event_pump
        with suspend_event_pump(), suspend_window_callbacks(self):
            outcome = action_import_service.import_animation(
                animation_mesh_fbx, skeleton_path, animations_folder, unreal, AF)
        if self._action_batch.active:
            self._action_batch_result = (outcome['state'], outcome['message'])
        self.infoMsg('info' if outcome['state'] == 'succeeded' else 'warning', outcome['message'])
        return outcome['state'] in ('succeeded', 'warning')

    def importFile(self):
        """
        导入Asset文件到UE（SkeletalMesh）
        """
        try:
            currentSelected, currentProject, currentType = self.getCurrentData()
        except:
            self.infoMsg("warning", 'Please select Character!!!')
            return

        for item in currentSelected:
            item_data = item.itemData()
            path = item_data[7].split('/Icon/')[0]
            role_name = item_data[1]
            asset_fbx_service.import_asset(path, currentType, role_name)

    def loadActionFiles(self, paths):
        self._startActionBatch("load", paths)

    def importActionFiles(self, paths):
        self._startActionBatch("import", paths)

    def _startActionBatch(self, operation, paths):
        if (self._state_closed or self._action_batch.active or self._copy_thread is not None
                or self._load_check.isRunning()):
            self.infoMsg("warning", u"已有资产或动作正在处理，请等待完成")
            return
        if self._action_batch.start(operation, list(paths), auto_advance=operation != "import"):
            if self.action_wgt is not None:
                self.action_wgt.setLoadBusy(True)
            self._updateLoadButton()
            if operation == "import":
                self._runActionImportBatch()

    def _runActionImportBatch(self):
        self._action_import_running = True
        self._action_import_result = None
        try:
            with ActionImportProgress(self, unreal, self._action_batch.total) as progress:
                while self._action_batch.active:
                    # Finish outside the modal scope, after restoring the tool.
                    if len(self._action_batch.results) == self._action_batch.total:
                        self._action_batch.nextItem()
                        break
                    if progress.shouldCancel():
                        self._action_batch.skipPending(u"用户取消，尚未导入")
                        break
                    path = self._action_batch.nextPath()
                    progress.advance(len(self._action_batch.results) + 1, path)
                    self._action_batch.nextItem()
        except Exception as exc:
            self.infoMsg("error", u"批量导入中断：{0}".format(exc))
            self._action_batch.skipPending(u"批量导入中断：{0}".format(exc), state="failed")
        finally:
            self._action_import_running = False
            result = self._action_import_result
            self._action_import_result = None
            if result is not None:
                self._onActionBatchFinished(result)

    def _runActionBatchItem(self, operation, path):
        if self._state_closed:
            self._action_batch.cancel()
            return
        self._action_batch_result = None
        self._action_batch_dispatching = True
        label = u"加载动作" if operation == "load" else u"导入动作 FBX"
        self.infoMsg("info", u"{0}：{1}".format(label, path))
        try:
            if operation == "load":
                self.loadActionFile(path)
            else:
                succeeded = self.importActionFile(path)
                if self._action_batch_result is None:
                    self._action_batch_result = (
                        "succeeded" if succeeded else "failed", "" if succeeded else u"导入未成功")
        except Exception as exc:
            self._action_batch_result = ("failed", str(exc))
        finally:
            self._action_batch_dispatching = False
        # Async copies advance only after their QThread has actually finished.
        if self._copy_thread is None:
            self._finishActionBatchItem()

    def _finishActionBatchItem(self):
        if self._action_batch.active and self._action_batch.current:
            state, message = self._action_batch_result or ("failed", u"操作结束但没有返回结果")
            self._action_batch.finishItem(state, message)
            self._action_batch_result = None

    def _onActionBatchFinished(self, result):
        if self._action_import_running:
            self._action_import_result = result
            return
        if self._state_closed:
            return
        if self.action_wgt is not None:
            self.action_wgt.setLoadBusy(False)
        self._updateLoadButton()
        items = result["items"]
        succeeded = sum(item["state"] in ("succeeded", "warning") for item in items)
        warnings = [item for item in items if item["state"] == "warning"]
        unsaved = [item for item in items if item["state"] == "unsaved"]
        skipped = sum(item["state"] == "skipped" for item in items)
        failed = [item for item in items if item["state"] == "failed"]
        label = u"批量加载动作" if result["operation"] == "load" else u"批量导入动作 FBX"
        summary = u"{0}完成：成功 {1}，跳过 {2}，失败 {3}".format(label, succeeded, skipped, len(failed))
        if result['operation'] == 'import':
            summary = u'{0}完成：成功 {1}（其中警告 {2}），未保存 {3}，跳过 {4}，失败 {5}'.format(
                label, succeeded, len(warnings), len(unsaved), skipped, len(failed))
        self.infoMsg("warning" if failed or warnings or unsaved else "info", summary)
        if failed or warnings or unsaved:
            labels = {'warning': u'已导入并保存（有警告）', 'unsaved': u'已导入，但未保存',
                      'failed': u'加载失败' if result['operation'] == 'load' else u'导入失败'}
            details = "\n\n".join(u"【{0}】{1}\n{2}".format(labels[item['state']], item["path"], item["message"])
                                   for item in items if item['state'] in labels)
            QtWidgets.QMessageBox.warning(self, label, summary + "\n\n" + details)
        elif result["operation"] == "load":
            QtWidgets.QMessageBox.information(self, label, summary)

    def loadActionFile(self, action_package=None):
        """加载同名动画包；缺少角色/道具时，经确认一并加载其 UE 发布包。"""
        if not action_package:
            return
        if (self._copy_thread is not None or self._load_check.isRunning()
                or (self._action_batch.active and not self._action_batch_dispatching)):
            self.infoMsg("warning", u"已有资产或动作正在加载，请等待完成")
            return
        try:
            context = action_service.action_context(action_package)
            include_asset = not action_service.asset_exists(context)
            if include_asset:
                reply = QtWidgets.QMessageBox.question(
                    self, u"先加载资产",
                    u"当前工程中不存在资产“{0}”。\n\n目标目录：{1}\n\n是否先加载该资产，再继续加载动作？".format(
                        context["asset_name"], context["game_folder"]),
                    QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No,
                    QtWidgets.QMessageBox.Yes)
                if reply != QtWidgets.QMessageBox.Yes:
                    if self._action_batch.active:
                        self._action_batch_result = ("skipped", u"用户取消先加载资产")
                    return
            plan = action_service.build_import_plan(action_package, include_asset=include_asset)
            if plan.get("different_files"):
                normalized_keeps = set(plan.get("keep_existing_files") or [])
                if not self._chooseConflictFiles(plan):
                    if self._action_batch.active:
                        self._action_batch_result = ("skipped", u"用户取消动作加载文件选择")
                    return
                # Our previously normalized animations remain intentional local
                # copies even when a prerequisite dependency needs a choice.
                plan["keep_existing_files"] = sorted(
                    normalized_keeps | set(plan.get("keep_existing_files") or []), key=str.lower)
            if self._state_closed:
                return
            if plan.get("state") == "ready":
                self._onActionCopyFinished(plan)
                return
            for warning in ue_asset_service.prepare_plan_overwrites(plan):
                self.infoMsg("warning", warning)
            if plan.get("overwrite_cancelled"):
                if self._action_batch.active:
                    self._action_batch_result = ("skipped", u"已取消覆盖，未开始加载动作")
                return
            if self._state_closed:
                return
            if self.action_wgt is not None:
                self.action_wgt.setLoadBusy(True)
            self.infoMsg("info", u"正在加载资产及动作…" if include_asset else u"正在加载动作…")
            thread = QtCore.QThread()
            worker = ue_asset_service.AssetCopyWorker(plan)
            worker.moveToThread(thread)
            thread.started.connect(worker.run)
            worker.progress.connect(self._onActionCopyProgress)
            worker.finished.connect(self._onActionCopyFinished)
            worker.failed.connect(self._onActionCopyFailed)
            worker.finished.connect(thread.quit)
            worker.failed.connect(thread.quit)
            worker.finished.connect(worker.deleteLater)
            worker.failed.connect(worker.deleteLater)
            thread.finished.connect(thread.deleteLater)
            thread.finished.connect(self._onCopyThreadFinished)
            self._copy_thread = thread
            self._copy_worker = worker
            self._updateLoadButton()
            thread.start()
        except Exception as exc:
            self._onActionCopyFailed(str(exc))

    def _onActionCopyProgress(self, percent, relative):
        if not self._state_closed:
            self.infoMsg("info", u"加载动作 {0}%：{1}".format(percent, relative))

    def _onActionCopyFinished(self, plan):
        if self._state_closed:
            return
        try:
            plan = action_service.register_import(plan)
            prerequisite = plan.get("prerequisite_plan")
            if prerequisite:
                self._rememberUEPlan(prerequisite, supersede_scan=True)
                root_key = self._sourceCacheKey(prerequisite["asset_root"])
                for index in range(self.main_listWgt.count()):
                    item = self.main_listWgt.item(index)
                    if self._sourceCacheKey(ue_asset_service.asset_root_from_item_data(item.itemData())) == root_key:
                        self._setItemUEPlan(item, prerequisite)
            if plan.get("action_skipped"):
                self.infoMsg("warning", plan["message"])
                if self._action_batch.active:
                    self._action_batch_result = ("skipped", plan["message"])
                return
            self.infoMsg("info", plan["message"])
            if self._action_batch.active:
                self._action_batch_result = ("succeeded", plan["message"])
            object_path = plan["main_object_path"]
            if not ue_asset_service.sync_to_content_browser(object_path):
                QtCore.QTimer.singleShot(250, lambda: (
                    ue_asset_service.sync_to_content_browser(object_path)
                    if not self._state_closed else None))
            if not self._action_batch.active:
                self._action_load_message = plan["message"]
                if self._copy_thread is None:
                    self._showActionLoadComplete()
        except Exception as exc:
            self._onActionCopyFailed(str(exc))

    def _showActionLoadComplete(self):
        message = self._action_load_message
        self._action_load_message = ""
        if message and not self._state_closed:
            QtWidgets.QMessageBox.information(self, u"加载动作完成", message)

    def _onActionCopyFailed(self, message):
        if not self._state_closed:
            self.infoMsg("error", message)
            if self._action_batch.active:
                self._action_batch_result = ("failed", str(message))
            else:
                QtWidgets.QMessageBox.warning(self, u"加载动作失败", str(message))

    def dropActionFiles(self, payload):
        if (self._copy_thread is not None or self._load_check.isRunning()
                or self._action_batch.active):
            self.infoMsg("warning", u"已有资产或动作正在处理，请等待完成")
            return
        from .action_drag_service import drop_action_files
        accepted, error = drop_action_files(payload, unreal)
        self.infoMsg("info" if accepted else "warning",
                     u"已交给 UE 导入，请在导入窗口中确认参数和骨架" if accepted else error)

    def importActionFile(self, action_fbx=None):
        """
        导入动作到 UE 该资产的 Action 文件夹下（作 AnimSequence）。由右侧动作库右键"导入动作FBX"触发，传动作 .fbx 全路径。
        """
        if not action_fbx:
            return False
        if (self._copy_thread is not None or self._load_check.isRunning()
                or (self._action_batch.active and not self._action_batch_dispatching)):
            self.infoMsg("warning", u"已有资产或动作正在处理，请等待完成")
            return False
        p = str(action_fbx).replace("\\", "/")
        if not os.path.isfile(p):
            message = u"找不到动作 FBX：{0}".format(p)
            self.infoMsg("error", message)
            if self._action_batch.active:
                self._action_batch_result = ("failed", message)
            return False
        character_name = p.split('/Action/')[0].split('/')[-1]
        type_name = p.split('/Action/')[0].split('/')[-2]
        character_folder = '/Game/Assets/{0}/{1}'.format(type_name, character_name)
        skeleton_path = '{0}/{1}_Skeleton'.format(character_folder, character_name)
        animations_folder = '{0}/Action'.format(character_folder)
        # 动画导入必须绑定已存在的骨架；骨架缺失时 Interchange 只会报含糊的"没有要导入的数据"。
        # 这里先明确检查：找不到就列出该目录下实际存在的骨架名，直接暴露"没 Import 资产"或"骨架命名/路径不符"。
        if unreal.load_asset(skeleton_path) is None:
            existing = []
            if unreal.EditorAssetLibrary.does_directory_exist(character_folder):
                for a in unreal.EditorAssetLibrary.list_assets(character_folder, recursive=True):
                    if 'Skeleton' in str(a):
                        existing.append(str(a))
            unreal.log_warning(u'导入动作失败：找不到骨架 {0}。该目录下现有骨架: {1}'.format(
                skeleton_path, existing or u'无（请先 Import 该资产以生成骨架）'))
            message = u"找不到骨架 {0}，请先导入该资产".format(skeleton_path)
            self.infoMsg("warning", message)
            if self._action_batch.active:
                self._action_batch_result = ("failed", message)
            return False
        try:
            with action_import_diagnostics.capture(p, skeleton_path, animations_folder, unreal):
                return self.importAniFBX(p, skeleton_path, animations_folder)
        except Exception as exc:
            self.infoMsg("error", str(exc))
            unreal.log_warning(u"导入动作失败：{0}\n{1}".format(p, exc))
            if self._action_batch.active:
                self._action_batch_result = ("failed", str(exc))
            return False

    @staticmethod
    def repathAssets(character_folder):
        """
        移动Material和Texture
        """
        asset_fbx_service.repath_assets(character_folder)

    def infoMsg(self, icon, text):
        """
        消息栏
        :param icon: "warning", "info", "error"
        :param text: str
        """
        messageBox.show_msg(self.msg_icon_label, icon,
                            self.msg_label, text)
