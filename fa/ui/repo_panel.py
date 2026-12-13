"""Asset Hub: federated multi-repository search, thumbnails and import."""

from __future__ import annotations

import concurrent.futures
import sys
from pathlib import Path

from PySide6.QtCore import QObject, QSize, Qt, Signal
from PySide6.QtGui import QIcon, QImage, QPixmap
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QComboBox, QFileDialog,
                               QFormLayout, QFrame, QGridLayout, QGroupBox, QHBoxLayout,
                               QLabel, QLineEdit, QListWidget, QListWidgetItem, QMenu,
                               QPushButton, QToolButton, QVBoxLayout)

from fa.config import AppConfig
from fa.contracts import REPO_LABELS, REPO_SOURCES, RemoteAsset
from fa.repos import RepoManager
from fa.repos.recent import (asset_from_record, key_for, merge, persist as persist_recent,
                             record_from_asset)


class _Bridge(QObject):
    searchDone = Signal(object, int)
    thumbDone = Signal(str, object)
    importDone = Signal(object, str)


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
        self._importing = False
        self._import_kind = ""
        self.project_dir_provider = None
        self._generation = 0
        self._page = 1
        self._query = ""
        self._assets: dict[str, RemoteAsset] = {}
        self._recent: list[dict] = []
        self._result = None
        self.bridge = _Bridge(self)
        self.bridge.searchDone.connect(self._search_done)
        self.bridge.thumbDone.connect(self._thumb_done)
        self.bridge.importDone.connect(self._import_done)
        self._build()
        self._load_settings()
        self._load_recent()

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

        import_row = QHBoxLayout()
        import_row.setSpacing(6)
        self.import_edit = QLineEdit()
        self.import_edit.setPlaceholderText(
            "owner/repo@branch#subfolder · or direct image URL")
        self.import_edit.returnPressed.connect(self._import_auto)
        self.github_button = QPushButton("Import GitHub")
        self.github_button.clicked.connect(self._import_github)
        self.url_button = QPushButton("Import URL")
        self.url_button.clicked.connect(self._import_url)
        import_row.addWidget(self.import_edit, 1)
        import_row.addWidget(self.github_button)
        import_row.addWidget(self.url_button)
        layout.addLayout(import_row)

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
        self.results.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.results.customContextMenuRequested.connect(self._card_menu)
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

        recent_header = QHBoxLayout()
        recent_header.setSpacing(6)
        recent_title = QLabel("RECENT IMPORTS")
        recent_title.setObjectName("sectiontitle")
        recent_header.addWidget(recent_title)
        recent_header.addStretch(1)
        self.recent_insert = QPushButton("Insert")
        self.recent_insert.setEnabled(False)
        self.recent_insert.clicked.connect(self._insert_recent)
        self.recent_clear = QPushButton("Clear")
        self.recent_clear.setEnabled(False)
        self.recent_clear.clicked.connect(self._clear_recent)
        recent_header.addWidget(self.recent_insert)
        recent_header.addWidget(self.recent_clear)
        layout.addLayout(recent_header)

        self.recent_list = QListWidget()
        self.recent_list.setMaximumHeight(96)
        self.recent_list.setAccessibleName("Recent Asset Hub imports")
        self.recent_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.recent_list.customContextMenuRequested.connect(self._recent_menu)
        self.recent_list.itemDoubleClicked.connect(lambda _: self._insert_recent())
        self.recent_list.itemSelectionChanged.connect(self._recent_selection_changed)
        layout.addWidget(self.recent_list)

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
        self.smithsonian_key = QLineEdit()
        self.smithsonian_key.setEchoMode(QLineEdit.EchoMode.Password)
        self.github_token = QLineEdit()
        self.github_token.setEchoMode(QLineEdit.EchoMode.Password)
        form.addRow("Unsplash key", self.unsplash_key)
        form.addRow("Pexels key", self.pexels_key)
        form.addRow("Pixabay key", self.pixabay_key)
        form.addRow("Smithsonian key", self.smithsonian_key)
        form.addRow("GitHub token", self.github_token)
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
        self.smithsonian_key.setText(settings.get("smithsonian_key") or "")
        self.github_token.setText(settings.get("github_token") or "")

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
            "smithsonian_key": self.smithsonian_key.text().strip(),
            "github_token": self.github_token.text().strip(),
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
        if self._closed or self._searching or self._importing:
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
        except RuntimeError as exc:
            self.status.setText(f"Thumbnail loader unavailable: {exc}")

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
        except Exception as exc:
            # Worker thread: report to stderr, never touch widgets here.
            sys.stderr.write(f"Frame Atelier: thumbnail failed for {asset.id}: {exc}\n")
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
            self._remember_recent(assets)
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
            self._prepare_i2v(assets[0])

    def _prepare_i2v(self, asset: RemoteAsset):
        self.status.setText(f"Preparing {asset.title or 'asset'} for I2V…")
        self.statusMessage.emit(self.status.text())
        self.i2vRequested.emit(asset)

    # -- recent imports -------------------------------------------------

    def _load_recent(self):
        self._recent = self.config.recent_assets()
        self._refresh_recent()

    def _refresh_recent(self):
        self.recent_list.clear()
        for record in self._recent:
            asset = asset_from_record(record)
            if asset is None:
                continue
            label = REPO_LABELS.get(asset.source, asset.source or "Asset")
            title = asset.title or (Path(asset.local_path).name
                                    if asset.local_path else "Asset")
            item = QListWidgetItem(f"{title} · {label}")
            item.setData(Qt.ItemDataRole.UserRole, record)
            item.setToolTip(f"{title}\n{label}\n{asset.license or 'Unknown license'}\n"
                            f"{asset.attribution}")
            self.recent_list.addItem(item)
        empty = not self._recent
        if empty:
            hint = QListWidgetItem("Nothing imported yet.")
            hint.setFlags(Qt.ItemFlag.NoItemFlags)
            self.recent_list.addItem(hint)
        self.recent_clear.setEnabled(not empty)
        self.recent_insert.setEnabled(False)

    def _recent_selection_changed(self):
        self.recent_insert.setEnabled(bool(self._selected_recent()))

    def _selected_recent(self) -> list[RemoteAsset]:
        assets = []
        for item in self.recent_list.selectedItems():
            record = item.data(Qt.ItemDataRole.UserRole)
            if not isinstance(record, dict):
                continue
            asset = asset_from_record(record)
            if asset is not None:
                assets.append(asset)
        return assets

    def _remember_recent(self, assets):
        assets = [asset for asset in assets if asset is not None]
        if not assets:
            return
        self._recent = merge(self._recent, assets)
        if not persist_recent(self.config, self._recent):
            self.status.setText("Recent imports could not be saved.")
        self._refresh_recent()

    def _insert_recent(self):
        assets = self._selected_recent()
        if not assets:
            return
        self._remember_recent(assets)
        plural = "asset" if len(assets) == 1 else "assets"
        self.status.setText(f"Inserting {len(assets)} recent {plural}…")
        self.insertRequested.emit(assets)

    def _clear_recent(self):
        if not self._recent:
            return
        self._recent = []
        if not persist_recent(self.config, self._recent):
            self.status.setText("Recent imports could not be saved.")
        self._refresh_recent()

    def _forget_recent(self, asset: RemoteAsset):
        record = record_from_asset(asset)
        if record is None:
            return
        marker = key_for(record)
        self._recent = [item for item in self._recent if key_for(item) != marker]
        if not persist_recent(self.config, self._recent):
            self.status.setText("Recent imports could not be saved.")
        self._refresh_recent()

    def _recent_menu(self, pos):
        item = self.recent_list.itemAt(pos)
        if item is None or not isinstance(item.data(Qt.ItemDataRole.UserRole), dict):
            return
        self.recent_list.setCurrentItem(item)
        asset = asset_from_record(item.data(Qt.ItemDataRole.UserRole))
        if asset is None:
            return
        menu = QMenu(self)
        insert = menu.addAction("Insert as Layer")
        i2v = menu.addAction("Send to I2V")
        copy = menu.addAction("Copy Attribution")
        menu.addSeparator()
        remove = menu.addAction("Remove from Recent")
        chosen = menu.exec(self.recent_list.viewport().mapToGlobal(pos))
        if chosen is insert:
            self._insert_recent()
        elif chosen is i2v:
            self._prepare_i2v(asset)
        elif chosen is copy:
            self._copy_asset(asset)
        elif chosen is remove:
            self._forget_recent(asset)

    # -- importers ------------------------------------------------------

    def _import_dir(self) -> Path:
        provider = self.project_dir_provider
        if callable(provider):
            try:
                root = Path(provider()).expanduser()
            except Exception as exc:
                sys.stderr.write(
                    f"Frame Atelier: import path unavailable ({exc}); using cwd\n")
                root = Path.cwd()
        else:
            root = Path.cwd()
        return root.parent / "assets" / "imported"

    def _import_auto(self):
        text = self.import_edit.text().strip().lower()
        if text.startswith(("http://", "https://")) and "github.com/" not in text:
            self._import_url()
        else:
            self._import_github()

    def _begin_import(self, kind: str):
        self._importing = True
        self._import_kind = kind
        self._generation += 1
        for widget in (self.github_button, self.url_button, self.search_button):
            widget.setEnabled(False)
        self.status.setText("Reading GitHub repository…" if kind == "github"
                           else "Downloading image…")

    def _finish_import(self, message: str | None = None):
        self._importing = False
        for widget in (self.github_button, self.url_button, self.search_button):
            widget.setEnabled(True)
        if message:
            self.status.setText(message)
            self.statusMessage.emit(message)

    def _import_github(self):
        if self._closed or self._importing:
            return
        spec = self.import_edit.text().strip()
        if not spec:
            self.status.setText("Type owner/repo before importing.")
            return
        self._begin_import("github")
        generation = self._generation
        try:
            future = self._executor.submit(self.manager.github_assets, spec, 1, 60)
        except RuntimeError as exc:
            self._finish_import(f"Import unavailable: {exc}")
            return
        future.add_done_callback(
            lambda done: self.bridge.importDone.emit(done, str(generation)))

    def _import_url(self):
        if self._closed or self._importing:
            return
        url = self.import_edit.text().strip()
        if not url:
            self.status.setText("Paste a direct image URL first.")
            return
        self._begin_import("url")
        generation = self._generation
        destination = self._import_dir()
        try:
            future = self._executor.submit(self.manager.import_url, url, destination)
        except RuntimeError as exc:
            self._finish_import(f"Import unavailable: {exc}")
            return
        future.add_done_callback(
            lambda done: self.bridge.importDone.emit(done, str(generation)))

    def _import_done(self, future, generation):
        if self._closed:
            return
        try:
            current = int(generation)
        except (TypeError, ValueError):
            current = self._generation
        if current != self._generation:
            return
        kind = self._import_kind
        try:
            payload = future.result()
        except Exception as exc:
            self._finish_import(f"Import failed: {exc}")
            return
        self._finish_import()
        if kind == "github":
            assets = list(getattr(payload, "assets", []) or [])
            errors = getattr(payload, "errors", {}) or {}
            self.results.clear()
            self._assets.clear()
            for asset in assets:
                self._add_asset(asset)
            self._remember_recent(assets)
            self.load_more.setEnabled(False)
            text = (f"Imported {len(assets)} image(s) from GitHub" if assets
                    else "No images found in that repository path")
            if errors:
                text += " · " + ", ".join(
                    f"{name}: {message}" for name, message in errors.items())
            self._finish_import(text)
            return
        asset, path = payload
        self._add_asset(asset)
        self._remember_recent([asset])
        for index in range(self.results.count()):
            item = self.results.item(index)
            if item.data(Qt.ItemDataRole.UserRole) == asset.id:
                self.results.setCurrentItem(item)
                break
        self._finish_import(f"Imported {Path(path).name} to assets/imported")

    def _card_menu(self, pos):
        item = self.results.itemAt(pos)
        if item is None:
            return
        self.results.setCurrentItem(item)
        menu = QMenu(self)
        i2v = menu.addAction("Send to I2V")
        i2i = menu.addAction("Send to Img2Img")
        insert = menu.addAction("Insert as Layer")
        chosen = menu.exec(self.results.viewport().mapToGlobal(pos))
        if chosen is i2v:
            self._send_i2v()
        elif chosen is i2i:
            self._send_i2i()
        elif chosen is insert:
            self._insert()

    def _copy_attribution(self):
        assets = self.selected_assets()
        if assets:
            self._copy_asset(assets[0])

    def _copy_asset(self, asset: RemoteAsset):
        try:
            text = self.manager.attribution(asset)
        except Exception:
            text = asset.attribution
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
        if self._closed:
            return
        self._closed = True
        self._searching = False
        self._importing = False
        self._executor.shutdown(wait=False, cancel_futures=True)

    def closeEvent(self, event):
        self.shutdown()
        super().closeEvent(event)
