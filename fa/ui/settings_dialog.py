"""Application settings dialog: Asset Hub sources and LM Studio connection."""

from __future__ import annotations

from PySide6.QtWidgets import (QCheckBox, QDialog, QDialogButtonBox, QDoubleSpinBox,
                               QFileDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit,
                               QListWidget, QMessageBox, QPushButton, QSpinBox, QTabWidget,
                               QVBoxLayout, QWidget)

from fa.config import AppConfig
from fa.contracts import LLMConfig


class SettingsDialog(QDialog):
    def __init__(self, config: AppConfig, repo_manager=None, repo_panel=None,
                 llm_panel=None, parent=None):
        super().__init__(parent)
        self.config = config
        self.repo_manager = repo_manager
        self.repo_panel = repo_panel
        self.llm_panel = llm_panel
        self.setWindowTitle("Frame Atelier settings")
        self.setMinimumWidth(460)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(10)
        tabs = QTabWidget()
        tabs.addTab(self._asset_tab(), "Asset Hub")
        tabs.addTab(self._llm_tab(), "AI Text")
        layout.addWidget(tabs, 1)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _asset_tab(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(8)
        settings = self.config.repo_settings()
        layout.addWidget(QLabel("Local libraries"))
        self.local_folders = QListWidget()
        self.local_folders.setMaximumHeight(120)
        for folder in settings.get("local_folders") or []:
            self.local_folders.addItem(str(folder))
        layout.addWidget(self.local_folders)
        folder_buttons = QHBoxLayout()
        add = QPushButton("Add folder")
        add.clicked.connect(self._add_folder)
        remove = QPushButton("Remove")
        remove.clicked.connect(self._remove_folder)
        folder_buttons.addWidget(add)
        folder_buttons.addWidget(remove)
        folder_buttons.addStretch(1)
        layout.addLayout(folder_buttons)

        form = QFormLayout()
        form.setVerticalSpacing(6)
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        self.unsplash_key = QLineEdit(settings.get("unsplash_key") or "")
        self.pexels_key = QLineEdit(settings.get("pexels_key") or "")
        self.pixabay_key = QLineEdit(settings.get("pixabay_key") or "")
        self.smithsonian_key = QLineEdit(settings.get("smithsonian_key") or "")
        self.github_token = QLineEdit(settings.get("github_token") or "")
        for field in (self.unsplash_key, self.pexels_key, self.pixabay_key,
                      self.smithsonian_key, self.github_token):
            field.setEchoMode(QLineEdit.EchoMode.Password)
            field.setPlaceholderText("Optional free API key")
        self.github_token.setPlaceholderText("Optional token; raises the GitHub rate limit")
        form.addRow("Unsplash key", self.unsplash_key)
        form.addRow("Pexels key", self.pexels_key)
        form.addRow("Pixabay key", self.pixabay_key)
        form.addRow("Smithsonian key", self.smithsonian_key)
        form.addRow("GitHub token", self.github_token)
        layout.addLayout(form)
        layout.addWidget(QLabel(
            "Wikimedia, Openverse, NASA, Library of Congress, The Met and "
            "Internet Archive need no key."))
        layout.addStretch(1)
        return page

    def _llm_tab(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(8)
        config = self.config.llm_config()
        form = QFormLayout()
        form.setVerticalSpacing(6)
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        self.base_url = QLineEdit(config.base_url or "http://127.0.0.1:1234")
        self.token = QLineEdit(config.api_token or "")
        self.token.setEchoMode(QLineEdit.EchoMode.Password)
        self.token.setPlaceholderText("Optional API token")
        self.model = QLineEdit(config.model or "")
        self.model.setPlaceholderText("Model key shown in LM Studio")
        self.temperature = QDoubleSpinBox()
        self.temperature.setRange(0, 2)
        self.temperature.setSingleStep(.05)
        self.temperature.setValue(float(config.temperature))
        self.max_tokens = QSpinBox()
        self.max_tokens.setRange(16, 32768)
        self.max_tokens.setValue(int(config.max_tokens))
        self.streaming = QCheckBox("Stream tokens")
        self.streaming.setChecked(bool(config.streaming))
        self.unload_before = QCheckBox("Unload LM Studio before T2I/T2V")
        self.unload_before.setChecked(bool(config.unload_before_generation))
        form.addRow("Server URL", self.base_url)
        form.addRow("API token", self.token)
        form.addRow("Model", self.model)
        form.addRow("Temperature", self.temperature)
        form.addRow("Max tokens", self.max_tokens)
        form.addRow(self.streaming)
        form.addRow(self.unload_before)
        layout.addLayout(form)
        layout.addWidget(QLabel("Start LM Studio's local server before refreshing models."))
        layout.addStretch(1)
        return page

    def _add_folder(self):
        folder = QFileDialog.getExistingDirectory(self, "Add local asset library")
        if folder:
            self.local_folders.addItem(folder)

    def _remove_folder(self):
        for item in self.local_folders.selectedItems():
            self.local_folders.takeItem(self.local_folders.row(item))

    def _save(self):
        settings = {
            "local_folders": [self.local_folders.item(i).text()
                              for i in range(self.local_folders.count())],
            "unsplash_key": self.unsplash_key.text().strip(),
            "pexels_key": self.pexels_key.text().strip(),
            "pixabay_key": self.pixabay_key.text().strip(),
            "smithsonian_key": self.smithsonian_key.text().strip(),
            "github_token": self.github_token.text().strip(),
        }
        self.config.set_repo_settings(settings)
        previous = self.config.llm_config()
        config = LLMConfig(
            base_url=self.base_url.text().strip() or "http://127.0.0.1:1234",
            api_token=self.token.text().strip(),
            model=self.model.text().strip(),
            temperature=float(self.temperature.value()),
            max_tokens=int(self.max_tokens.value()),
            timeout=previous.timeout,
            streaming=self.streaming.isChecked(),
            unload_before_generation=self.unload_before.isChecked(),
        )
        self.config.set_llm_config(config)
        try:
            self.config.save()
        except OSError as exc:
            QMessageBox.warning(
                self, "Frame Atelier", f"Could not save settings: {exc}")
            return
        if self.repo_manager is not None and hasattr(self.repo_manager, "reconfigure"):
            self.repo_manager.reconfigure(settings)
        if self.repo_panel is not None and hasattr(self.repo_panel, "_load_settings"):
            self.repo_panel._load_settings()
        if self.llm_panel is not None:
            self.llm_panel.apply_config(config)
        self.accept()
