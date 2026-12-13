"""Asset Hub: federated multi-repository search, thumbnails and import."""

from __future__ import annotations

import concurrent.futures
from pathlib import Path

from PySide6.QtCore import QObject, QSize, Qt, Signal
from PySide6.QtGui import QIcon, QImage, QPixmap
from PySide6.QtWidgets import (QAbstractItemView, QComboBox, QFileDialog, QFormLayout,
                               QFrame, QGridLayout, QGroupBox, QHBoxLayout, QLabel, QLineEdit,
                               QListWidget, QListWidgetItem, QPushButton, QToolButton,
                               QVBoxLayout)

from fa.config import AppConfig
from fa.contracts import REPO_LABELS, REPO_SOURCES, RemoteAsset
from fa.repos import RepoManager


class _Bridge(QObject):
    searchDone = Signal(object, int)
    thumbDone = Signal(str, object)


class RepoPanel(QFrame):
    insertRequested = Signal(list)
    replaceRequested = Signal(object)
    img2imgRequested = Signal(object)
    i2vRequested = Signal(object)
    keywordsRequested = Signal(str)
    statusMessage = Signal(str)

    def __init__(self, manager: RepoManager | None = None,
                 config: AppConfig | None = None, parent=None):
        super().__init__(parent)
        self.config = config or AppConfig()
        self.manager = manager or RepoManager(self.config.repo_settings())
        self.setObjectName("panel")
        self._executor = concurrent.futures.ThreadPoolExecutor(
            max_workers=4, thread_name_prefix="fa-repo-ui")
        self._closed = False
        self._searching = False
        self._generation = 0
        self._page = 1
        self._query = ""
        self._assets: dict[str, RemoteAsset] = {}
        self._result = None
        self.bridge = _Bridge(self)
        self.bridge.searchDone.connect(self._search_done)
        self.bridge.thumbDone.connect(self._thumb_done)
        self._build()
        self._load_settings()

    def _build(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(8)
        header = QHBoxLayout()
        title = QLabel("ASSET HUB")
        title.setObjectName("sectiontitle")
        header.addWidget(title)
        header.addStretch(1)
        self.settings_button = QToolButton()
        self.settings_button.setText("Settings")
        self.settings_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        self.settings_button.clicked.connect(
            lambda: self._toggle_settings(not self.advanced_toggle.isChecked()))
        header.addWidget(self.settings_button)
        layout.addLayout(header)

        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Search stock, public-domain and local assets…")
        self.search_edit.returnPressed.connect(self.search)
        layout.addWidget(self.search_edit)
        search_row = QHBoxLayout()
        search_row.setSpacing(6)
        self.search_button = QPushButton("Search")
        self.search_button.clicked.connect(self.search)
        self.keyword_button = QPushButton("AI Keywords")
        self.keyword_button.clicked.connect(self._request_keywords)
        search_row.addWidget(self.search_button, 1)
        search_row.addWidget(self.keyword_button, 1)
        layout.addLayout(search_row)

        filters = QFormLayout()
        filters.setContentsMargins(0, 0, 0, 0)
        filters.setHorizontalSpacing(8)
        filters.setVerticalSpacing(5)
        filters.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        self.repo_filter = QComboBox()
        self.repo_filter.addItem("All repositories", None)
        for source in REPO_SOURCES:
            self.repo_filter.addItem(REPO_LABELS.get(source, source), source)
        self.orientation = QComboBox()
        for label, value in (("Any orientation", "all"), ("Landscape", "landscape"),
                             ("Portrait", "portrait"), ("Square", "square")):
            self.orientation.addItem(label, value)
        filters.addRow("Repository", self.repo_filter)
        filters.addRow("Shape", self.orientation)
        layout.addLayout(filters)

        self.results = QListWidget()
        self.results.setViewMode(QListWidget.ViewMode.IconMode)
        self.results.setResizeMode(QListWidget.ResizeMode.Adjust)
        self.results.setMovement(QListWidget.Movement.Static)
        self.results.setIconSize(QSize(120, 84))
        self.results.setGridSize(QSize(136, 116))
        self.results.setSpacing(5)
        self.results.setWordWrap(True)
        self.results.setUniformItemSizes(True)
        self.results.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.results.itemSelectionChanged.connect(self._selection_changed)
        self.results.itemDoubleClicked.connect(lambda _: self._insert())
        layout.addWidget(self.results, 1)

        self.insert_button = QPushButton("Insert as Layer")
        self.insert_button.clicked.connect(self._insert)
        self.replace_button = QPushButton("Replace Selected")
        self.replace_button.clicked.connect(self._replace)
        self.img2img_button = QPushButton("Send to Img2Img")
        self.img2img_button.clicked.connect(self._send_i2i)
        self.i2v_button = QPushButton("Send to I2V")
        self.i2v_button.clicked.connect(self._send_i2v)
        self.copy_button = QPushButton("Copy Attribution")
        self.copy_button.clicked.connect(self._copy_attribution)
        actions = QGridLayout()
        actions.setContentsMargins(0, 0, 0, 0)
        actions.setHorizontalSpacing(6)
        actions.setVerticalSpacing(6)
        actions.addWidget(self.insert_button, 0, 0)
        actions.addWidget(self.replace_button, 0, 1)
        actions.addWidget(self.img2img_button, 1, 0)
        actions.addWidget(self.i2v_button, 1, 1)
        actions.addWidget(self.copy_button, 2, 0, 1, 2)
        for widget in (self.insert_button, self.replace_button, self.img2img_button,
                       self.i2v_button, self.copy_button):
            widget.setEnabled(False)
        layout.addLayout(actions)

        bottom = QHBoxLayout()
        self.status = QLabel("Search every enabled repository at once.")
        self.status.setObjectName("scene")
        self.status.setWordWrap(True)
        self.load_more = QPushButton("Load More")
        self.load_more.setEnabled(False)
        self.load_more.clicked.connect(self._load_more)
        bottom.addWidget(self.status, 1)
        bottom.addWidget(self.load_more)
        layout.addLayout(bottom)

        self.advanced_toggle = QToolButton()
        self.advanced_toggle.setText("Advanced · folders & API keys")
        self.advanced_toggle.setCheckable(True)
        self.advanced_toggle.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        self.advanced_toggle.setArrowType(Qt.ArrowType.RightArrow)
        self.advanced_toggle.toggled.connect(self._toggle_settings)
        layout.addWidget(self.advanced_toggle)

        self.settings_box = QGroupBox("Local folders & optional API keys")
        form = QFormLayout(self.settings_box)
        form.setContentsMargins(8, 8, 8, 8)
        form.setVerticalSpacing(6)
        self.local_folders = QListWidget()
        self.local_folders.setMaximumHeight(82)
        folder_row = QHBoxLayout()
        folder_row.addWidget(self.local_folders, 1)
        folder_buttons = QVBoxLayout()
        self.add_folder_button = QPushButton("Add")
        self.add_folder_button.clicked.connect(self._add_folder)
        self.remove_folder_button = QPushButton("Remove")
        self.remove_folder_button.clicked.connect(self._remove_folder)
        folder_buttons.addWidget(self.add_folder_button)
        folder_buttons.addWidget(self.remove_folder_button)
        folder_row.addLayout(folder_buttons)
        form.addRow("Local library", folder_row)
        self.unsplash_key = QLineEdit()
        self.unsplash_key.setEchoMode(QLineEdit.EchoMode.Password)
        self.pexels_key = QLineEdit()
        self.pexels_key.setEchoMode(QLineEdit.EchoMode.Password)
        self.pixabay_key = QLineEdit()
        self.pixabay_key.setEchoMode(QLineEdit.EchoMode.Password)
        form.addRow("Unsplash key", self.unsplash_key)
        form.addRow("Pexels key", self.pexels_key)
        form.addRow("Pixabay key", self.pixabay_key)
        self.save_settings_button = QPushButton("Save Asset Hub Settings")
        self.save_settings_button.clicked.connect(self.save_settings)
        form.addRow(self.save_settings_button)
        self.settings_box.hide()
        layout.addWidget(self.settings_box)

    # -- settings -------------------------------------------------------
    def _toggle_settings(self, checked=None):
        visible = self.advanced_toggle.isChecked() if checked is None else bool(checked)
        self.advanced_toggle.setChecked(visible)
        self.advanced_toggle.setArrowType(
            Qt.ArrowType.DownArrow if visible else Qt.ArrowType.RightArrow)
        self.settings_box.setVisible(visible)

    def _load_settings(self):
        settings = self.config.repo_settings()
        self.local_folders.clear()
        for folder in settings.get("local_folders") or []:
            self.local_folders.addItem(str(folder))
        self.unsplash_key.setText(settings.get("unsplash_key") or "")
        self.pexels_key.setText(settings.get("pexels_key") or "")
        self.pixabay_key.setText(settings.get("pixabay_key") or "")

    def _add_folder(self):
        folder = QFileDialog.getExistingDirectory(self, "Add local asset library")
        if folder:
            self.local_folders.addItem(folder)

    def _remove_folder(self):
        for item in self.local_folders.selectedItems():
            self.local_folders.takeItem(self.local_folders.row(item))

    def settings(self) -> dict:
        return {
            "local_folders": [self.local_folders.item(i).text()
                              for i in range(self.local_folders.count())],
            "unsplash_key": self.unsplash_key.text().strip(),
            "pexels_key": self.pexels_key.text().strip(),
            "pixabay_key": self.pixabay_key.text().strip(),
        }

    def save_settings(self):
        settings = self.settings()
        self.config.set_repo_settings(settings)
        try:
            self.config.save()
        except OSError as exc:
            self.status.setText(f"Could not save settings: {exc}")
            return
        if hasattr(self.manager, "reconfigure"):
            self.manager.reconfigure(settings)
        self.status.setText("Asset Hub settings saved.")
        self.statusMessage.emit("Asset Hub settings saved.")

    # -- search ---------------------------------------------------------
    def search(self):
        if self._closed or self._searching:
            return
        query = self.search_edit.text().strip()
        if not query:
            self.status.setText("Type a search query first.")
            return
        source = self.repo_filter.currentData()
        if source and hasattr(self.manager, "provider_names") and \
                source not in self.manager.provider_names():
            self.status.setText(
                "This repository is not enabled. Add its key or a local folder in settings.")
            return
        self._query = query
        self._page = 1
        self._generation += 1
        self.results.clear()
        self._assets.clear()
        self._result = None
        self.load_more.setEnabled(False)
        self._start_page(1)

    def _load_more(self):
        if self._closed or self._searching or self._result is None or not self._query:
            return
        self._page += 1
        self._start_page(self._page)

    def _start_page(self, page: int):
        if self._closed:
            return
        source = self.repo_filter.currentData()
        sources = [source] if source else None
        orientation = self.orientation.currentData() or "all"
        generation = self._generation
        self._searching = True
        self.status.setText(f"Searching {self._query!r}…")
        self.search_button.setEnabled(False)
        self.load_more.setEnabled(False)
        try:
            future = self._executor.submit(
                self.manager.search, self._query, page, 24, orientation, "all", sources)
        except RuntimeError as exc:
            self._searching = False
            self.search_button.setEnabled(True)
            self.status.setText(f"Search unavailable: {exc}")
            return
        future.add_done_callback(
            lambda done: self.bridge.searchDone.emit(done, generation))

    def _search_done(self, future, generation: int):
        if self._closed or generation != self._generation:
            return
        self._searching = False
        self.search_button.setEnabled(True)
        try:
            result = future.result()
        except Exception as exc:
            self.load_more.setEnabled(False)
            self.status.setText(f"Search failed: {exc}")
            return
        self._result = result
        if generation == self._generation and self._page == 1:
            self.results.clear()
            self._assets.clear()
        for asset in result.assets:
            self._add_asset(asset)
        self.load_more.setEnabled(bool(result.has_more))
        errors = ", ".join(f"{name}: {message}"
                           for name, message in (result.errors or {}).items())
        count = self.results.count()
        self.status.setText(f"{count} results" + (f" · {errors}" if errors else ""))
        self.statusMessage.emit(self.status.text())

    def _add_asset(self, asset: RemoteAsset):
        if asset.id in self._assets:
            return
        self._assets[asset.id] = asset
        item = QListWidgetItem(asset.title or asset.id)
        item.setData(Qt.ItemDataRole.UserRole, asset.id)
        try:
            attribution = self.manager.attribution(asset)
        except Exception:
            attribution = asset.attribution
        item.setToolTip(
            f"{asset.title}\n{asset.dimensions}\n{asset.license or 'Unknown license'}\n"
            f"{attribution}")
        item.setIcon(QIcon(self._placeholder()))
        item.setSizeHint(QSize(130, 112))
        self.results.addItem(item)
        try:
            self._executor.submit(self._read_thumb, asset)
        except RuntimeError:
            pass

    @staticmethod
    def _placeholder() -> QPixmap:
        pixmap = QPixmap(120, 84)
        pixmap.fill(Qt.GlobalColor.darkGray)
        return pixmap

    def _read_thumb(self, asset: RemoteAsset):
        if self._closed:
            return
        try:
            path = self.manager.thumbnail_path(asset)
            data = Path(path).read_bytes() if path and Path(path).is_file() else None
        except Exception:
            data = None
        self.bridge.thumbDone.emit(asset.id, data)

    def _thumb_done(self, asset_id: str, data):
        if self._closed or not data:
            return
        image = QImage.fromData(data)
        if image.isNull():
            return
        pixmap = QPixmap.fromImage(image).scaled(
            120, 84, Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation)
        for index in range(self.results.count()):
            item = self.results.item(index)
            if item.data(Qt.ItemDataRole.UserRole) == asset_id:
                item.setIcon(QIcon(pixmap))
                break

    # -- actions --------------------------------------------------------
    def selected_assets(self) -> list[RemoteAsset]:
        assets = []
        for item in self.results.selectedItems():
            asset = self._assets.get(item.data(Qt.ItemDataRole.UserRole))
            if asset is not None:
                assets.append(asset)
        return assets

    def _selection_changed(self):
        enabled = bool(self.results.selectedItems())
        for widget in (self.insert_button, self.replace_button, self.img2img_button,
                       self.i2v_button, self.copy_button):
            widget.setEnabled(enabled)

    def _insert(self):
        assets = self.selected_assets()
        if assets:
            self.insertRequested.emit(assets)

    def _replace(self):
        assets = self.selected_assets()
        if assets:
            self.replaceRequested.emit(assets[0])

    def _send_i2i(self):
        assets = self.selected_assets()
        if assets:
            self.img2imgRequested.emit(assets[0])

    def _send_i2v(self):
        assets = self.selected_assets()
        if assets:
            self.i2vRequested.emit(assets[0])

    def _copy_attribution(self):
        assets = self.selected_assets()
        if not assets:
            return
        try:
            text = self.manager.attribution(assets[0])
        except Exception:
            text = assets[0].attribution
        from PySide6.QtWidgets import QApplication
        QApplication.clipboard().setText(text)
        self.status.setText("Attribution copied.")
        self.statusMessage.emit("Attribution copied.")

    def _request_keywords(self):
        concept = self.search_edit.text().strip()
        if not concept:
            self.status.setText("Type a scene concept before asking AI for keywords.")
            return
        self.keywordsRequested.emit(concept)

    def apply_keywords(self, queries):
        queries = [str(query).strip() for query in (queries or []) if str(query).strip()]
        if not queries:
            return
        self.search_edit.setText(queries[0])
        self.status.setText("AI keywords: " + " · ".join(queries))
        self.search()

    def shutdown(self):
        self._closed = True
        self._searching = False
        self._executor.shutdown(wait=False, cancel_futures=True)

    def closeEvent(self, event):
        self.shutdown()
        super().closeEvent(event)
