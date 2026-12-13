"""LM Studio drawer: local text workflows with streaming and VRAM handoff."""

from __future__ import annotations

import concurrent.futures
from copy import deepcopy

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDoubleSpinBox, QFormLayout,
                               QFrame, QHBoxLayout, QLabel, QLineEdit, QPlainTextEdit,
                               QPushButton, QScrollArea, QSpinBox, QToolButton, QVBoxLayout,
                               QWidget)

from fa.config import AppConfig
from fa.contracts import LLMConfig
from fa.llm import LLMError, LLMWorker, LMStudioClient, TITLE_STYLES


class _Bridge(QObject):
    modelsReady = Signal(bool, str, list)
    unloadReady = Signal(bool, str)


class LLMPanel(QFrame):
    promptReady = Signal(str, str)
    copyReady = Signal(str)
    sceneReady = Signal(str)
    queriesReady = Signal(list)
    statusMessage = Signal(str)

    def __init__(self, config: AppConfig | None = None,
                 worker: LLMWorker | None = None, parent=None):
        super().__init__(parent)
        self.config = config or AppConfig()
        self.llm_config = self.config.llm_config()
        self.worker = worker or LLMWorker()
        self._closed = False
        self._job_id = None
        self._emitted: set[str] = set()
        self._project = None
        self._aspect = None
        self._executor = concurrent.futures.ThreadPoolExecutor(
            max_workers=2, thread_name_prefix="fa-llm-ui")
        self.bridge = _Bridge(self)
        self.bridge.modelsReady.connect(self._models_ready)
        self.bridge.unloadReady.connect(self._unload_ready)
        self.setObjectName("panel")
        self._build()
        self.apply_config(self.llm_config)
        self._workflow_changed()
        self.timer = QTimer(self)
        self.timer.setInterval(120)
        self.timer.timeout.connect(self.poll)
        self.timer.start()

    # -- layout ---------------------------------------------------------
    def _build(self):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(8)
        scroll.setWidget(content)
        outer.addWidget(scroll)
        title = QLabel("AI TEXT · LM STUDIO")
        title.setObjectName("sectiontitle")
        layout.addWidget(title)

        form = QFormLayout()
        form.setContentsMargins(0, 0, 0, 0)
        form.setVerticalSpacing(6)
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        self.workflow = QComboBox()
        for label, workflow, mode in (
                ("Prompt Enhancer · Image", "prompt_enhancer", "image"),
                ("Prompt Enhancer · Video", "prompt_enhancer", "video"),
                ("Title / Copy", "title_copy", None),
                ("Scene Art Director", "scene_director", None),
                ("Repo Query", "repo_query", None)):
            self.workflow.addItem(label, (workflow, mode))
        self.workflow.currentIndexChanged.connect(self._workflow_changed)
        form.addRow("Workflow", self.workflow)
        self.style = QComboBox()
        self.style.addItems(list(TITLE_STYLES))
        form.addRow("Copy style", self.style)
        self.model = QComboBox()
        self.model.setEditable(True)
        self.model.setPlaceholderText("Choose a local model")
        form.addRow("Model", self.model)
        layout.addLayout(form)

        self.test_button = QPushButton("Test / Refresh Models")
        self.test_button.clicked.connect(self.test_and_refresh)
        layout.addWidget(self.test_button)

        self.input = QPlainTextEdit()
        self.input.setPlaceholderText("Rough idea, title brief, scene concept or repo query…")
        self.input.setMaximumHeight(86)
        layout.addWidget(self.input)
        controls = QHBoxLayout()
        controls.setSpacing(6)
        self.run_button = QPushButton("Run")
        self.run_button.setObjectName("primary")
        self.run_button.clicked.connect(self.run_workflow)
        self.cancel_button = QPushButton("Cancel")
        self.cancel_button.setEnabled(False)
        self.cancel_button.clicked.connect(self.cancel)
        controls.addWidget(self.run_button, 1)
        controls.addWidget(self.cancel_button, 1)
        layout.addLayout(controls)
        self.output = QPlainTextEdit()
        self.output.setReadOnly(True)
        self.output.setPlaceholderText("Streaming output appears here.")
        self.output.setMinimumHeight(140)
        layout.addWidget(self.output, 1)
        self.status = QLabel("LM Studio is optional; start it locally to generate text.")
        self.status.setObjectName("scene")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)

        self.advanced_toggle = QToolButton()
        self.advanced_toggle.setText("Advanced · server, sampling, VRAM")
        self.advanced_toggle.setCheckable(True)
        self.advanced_toggle.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        self.advanced_toggle.setArrowType(Qt.ArrowType.RightArrow)
        self.advanced_toggle.toggled.connect(self._toggle_advanced)
        layout.addWidget(self.advanced_toggle)

        self.advanced = QFrame()
        advanced = QVBoxLayout(self.advanced)
        advanced.setContentsMargins(0, 0, 0, 0)
        advanced.setSpacing(6)
        server = QFormLayout()
        server.setContentsMargins(0, 0, 0, 0)
        server.setVerticalSpacing(6)
        server.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        self.base_url = QLineEdit("http://127.0.0.1:1234")
        self.base_url.setPlaceholderText("http://127.0.0.1:1234")
        self.token = QLineEdit()
        self.token.setEchoMode(QLineEdit.EchoMode.Password)
        self.token.setPlaceholderText("Optional API token")
        server.addRow("Server", self.base_url)
        server.addRow("Token", self.token)
        self.temperature = QDoubleSpinBox()
        self.temperature.setRange(0, 2)
        self.temperature.setSingleStep(.05)
        self.temperature.setValue(.7)
        self.max_tokens = QSpinBox()
        self.max_tokens.setRange(16, 32768)
        self.max_tokens.setValue(512)
        sampling = QHBoxLayout()
        sampling.addWidget(QLabel("Temp"))
        sampling.addWidget(self.temperature)
        sampling.addWidget(QLabel("Max"))
        sampling.addWidget(self.max_tokens)
        server.addRow("Sampling", sampling)
        self.streaming = QCheckBox("Stream tokens")
        self.streaming.setChecked(True)
        self.unload_before = QCheckBox("Unload before T2I/T2V")
        self.unload_before.setChecked(True)
        self.unload_before.toggled.connect(self._persist_unload_toggle)
        server.addRow(self.streaming)
        server.addRow(self.unload_before)
        advanced.addLayout(server)
        self.unload_button = QPushButton("Unload Model (Free VRAM)")
        self.unload_button.clicked.connect(self.unload_model)
        advanced.addWidget(self.unload_button)
        self.save_button = QPushButton("Save AI Text Settings")
        self.save_button.clicked.connect(self.save_config)
        advanced.addWidget(self.save_button)
        self.advanced.hide()
        layout.addWidget(self.advanced)
        layout.addStretch(1)

    def _toggle_advanced(self, checked):
        self.advanced.setVisible(bool(checked))
        self.advanced_toggle.setArrowType(
            Qt.ArrowType.DownArrow if checked else Qt.ArrowType.RightArrow)

    def _workflow_changed(self):
        workflow, _ = self.workflow.currentData() or ("prompt_enhancer", "image")
        self.style.setEnabled(workflow == "title_copy")

    # -- config ---------------------------------------------------------
    def apply_config(self, config: LLMConfig):
        self.llm_config = config
        self.base_url.setText(config.base_url or "http://127.0.0.1:1234")
        self.token.setText(config.api_token or "")
        self.temperature.setValue(float(config.temperature))
        self.max_tokens.setValue(int(config.max_tokens))
        self.streaming.setChecked(bool(config.streaming))
        self.unload_before.setChecked(bool(config.unload_before_generation))
        if config.model:
            index = self.model.findText(config.model)
            if index < 0:
                self.model.addItem(config.model)
                index = self.model.findText(config.model)
            self.model.setCurrentIndex(index)
        else:
            self.model.setCurrentText("")

    def current_config(self) -> LLMConfig:
        config = self.config.llm_config()
        config.base_url = self.base_url.text().strip() or "http://127.0.0.1:1234"
        config.api_token = self.token.text().strip()
        config.model = self.model.currentText().strip()
        config.temperature = float(self.temperature.value())
        config.max_tokens = int(self.max_tokens.value())
        config.streaming = self.streaming.isChecked()
        config.unload_before_generation = self.unload_before.isChecked()
        return config

    def save_config(self):
        config = self.current_config()
        self.llm_config = config
        self.config.set_llm_config(config)
        try:
            self.config.save()
        except OSError as exc:
            self.status.setText(f"Could not save settings: {exc}")
            return
        self.status.setText("LM Studio settings saved.")
        self.statusMessage.emit("LM Studio settings saved.")

    def set_project(self, project, aspect=None):
        self._project = project
        self._aspect = aspect

    def _scene_project(self):
        project = deepcopy(self._project or {})
        if self._aspect:
            project["aspect"] = self._aspect
        return project

    def _persist_unload_toggle(self, value):
        config = self.config.llm_config()
        config.unload_before_generation = bool(value)
        self.config.set_llm_config(config)
        try:
            self.config.save()
        except OSError as exc:
            self.status.setText(f"Could not save the unload preference: {exc}")

    # -- workflows ------------------------------------------------------
    def _payload(self, workflow: str, mode: str | None) -> dict:
        text = self.input.toPlainText().strip()
        if workflow == "prompt_enhancer":
            return {"prompt": text, "mode": mode or "image"}
        if workflow == "title_copy":
            return {"brief": text, "style": self.style.currentText(), "count": 3}
        if workflow == "scene_director":
            return {"project": self._scene_project()}
        if workflow == "repo_query":
            return {"concept": text}
        raise ValueError(f"Unknown workflow: {workflow!r}")

    def _start(self, workflow: str, payload: dict):
        config = self.current_config()
        if self._job_id:
            job = self.worker.get(self._job_id)
            if job is not None and job.active:
                self.worker.cancel(self._job_id)
        try:
            job = self.worker.submit(workflow, payload, config)
        except Exception as exc:
            self.status.setText(f"Could not start LM Studio job: {exc}")
            return None
        self._job_id = job.id
        self._emitted.discard(job.id)
        self.output.clear()
        self.run_button.setEnabled(False)
        self.cancel_button.setEnabled(True)
        self.status.setText(f"Running {workflow.replace('_', ' ')}…")
        self.statusMessage.emit(self.status.text())
        return job

    def run_workflow(self):
        workflow, mode = self.workflow.currentData() or ("prompt_enhancer", "image")
        if workflow in ("prompt_enhancer", "title_copy", "repo_query"):
            if not self.input.toPlainText().strip():
                self.status.setText("Add a prompt or brief first.")
                return
        self._start(workflow, self._payload(workflow, mode))

    def enhance_prompt(self, idea: str, mode: str = "image"):
        idea = (idea or "").strip()
        if not idea:
            self.status.setText("Add a rough prompt before asking LM Studio.")
            return
        self.input.setPlainText(idea)
        self._start("prompt_enhancer", {"prompt": idea, "mode": mode})

    def generate_copy(self, brief: str, style: str | None = None):
        brief = (brief or "").strip()
        if not brief:
            self.status.setText("Add a text brief before asking LM Studio.")
            return
        if style:
            index = self.style.findText(style)
            if index >= 0:
                self.style.setCurrentIndex(index)
        self.input.setPlainText(brief)
        self._start("title_copy", {"brief": brief, "style": self.style.currentText(),
                                   "count": 3})

    def scene_director(self, project=None):
        if project is None:
            scene = self._scene_project()
        else:
            scene = deepcopy(project)
            if self._aspect:
                scene["aspect"] = self._aspect
        payload = {"project": scene}
        self.input.setPlainText("Art-direct the current scene.")
        self._start("scene_director", payload)

    def repo_keywords(self, concept: str):
        concept = (concept or "").strip()
        if not concept:
            self.status.setText("Add a scene concept first.")
            return
        self.input.setPlainText(concept)
        self._start("repo_query", {"concept": concept})

    def cancel(self):
        if self._job_id:
            self.worker.cancel(self._job_id)
            self.status.setText("Canceling LM Studio request…")

    # -- worker polling -------------------------------------------------
    def poll(self):
        if self._closed or not self._job_id:
            return
        job = self.worker.get(self._job_id)
        if job is None:
            return
        if job.text and self.output.toPlainText() != job.text:
            self.output.setPlainText(job.text)
        if job.finished and self._job_id not in self._emitted:
            self._emitted.add(self._job_id)
            self.run_button.setEnabled(True)
            self.cancel_button.setEnabled(False)
            self._finish(job)

    def _finish(self, job):
        if job.status == "canceled":
            self.status.setText("LM Studio request canceled.")
            return
        if job.status == "failed":
            self.status.setText(f"LM Studio error: {job.error}")
            self.output.setPlainText(job.error)
            self.statusMessage.emit(self.status.text())
            return
        result = job.result or {}
        if job.workflow == "prompt_enhancer":
            positive = str(result.get("positive") or job.text)
            negative = str(result.get("negative") or "")
            self.status.setText("Prompt enhanced.")
            self.promptReady.emit(positive, negative)
        elif job.workflow == "title_copy":
            titles = result.get("titles") or [job.text]
            if titles:
                self.copyReady.emit(str(titles[0]))
            self.status.setText(f"Generated {len(titles)} title(s).")
        elif job.workflow == "scene_director":
            self.sceneReady.emit(str(result.get("text") or job.text))
            self.status.setText("Scene direction ready.")
        elif job.workflow == "repo_query":
            queries = result.get("queries") or []
            self.queriesReady.emit(list(queries))
            self.status.setText(f"Generated {len(queries)} search queries.")
        self.statusMessage.emit(self.status.text())

    # -- model management ----------------------------------------------
    def test_and_refresh(self):
        if self._closed:
            return
        config = self.current_config()
        self.save_config()
        self.test_button.setEnabled(False)
        self.status.setText("Testing LM Studio…")

        def probe():
            client = LMStudioClient(config)
            try:
                names = client.list_models()
                return True, f"LM Studio ready at {config.base_url} ({len(names)} models)", names
            except LLMError as exc:
                return False, str(exc), []
            finally:
                client.close()

        future = self._executor.submit(probe)
        future.add_done_callback(self._models_done)

    def _models_done(self, future):
        if self._closed:
            return
        try:
            ok, message, models = future.result()
        except Exception as exc:
            ok, message, models = False, str(exc), []
        self.bridge.modelsReady.emit(ok, message, models)

    def _models_ready(self, ok, message, models):
        self.test_button.setEnabled(True)
        self.status.setText(message)
        if models:
            current = self.model.currentText()
            self.model.blockSignals(True)
            self.model.clear()
            self.model.addItems(models)
            if current in models:
                self.model.setCurrentText(current)
            self.model.blockSignals(False)
        self.statusMessage.emit(message)

    def unload_model(self):
        if self._closed:
            return
        config = self.current_config()
        self.save_config()
        self.unload_button.setEnabled(False)
        self.status.setText("Unloading LM Studio model…")

        def work():
            client = LMStudioClient(config)
            try:
                client.unload_model(config.model or None)
                return True, "LM Studio model unloaded; VRAM released."
            except LLMError as exc:
                return False, str(exc)
            finally:
                client.close()

        future = self._executor.submit(work)
        future.add_done_callback(self._unload_done)

    def _unload_done(self, future):
        if self._closed:
            return
        try:
            ok, message = future.result()
        except Exception as exc:
            ok, message = False, str(exc)
        self.bridge.unloadReady.emit(ok, message)

    def _unload_ready(self, ok, message):
        self.unload_button.setEnabled(True)
        self.status.setText(message)
        self.statusMessage.emit(message)

    def unload_for_generation(self) -> bool:
        """Synchronous short-timeout handoff used before ComfyUI jobs."""
        if not self.unload_before.isChecked():
            return False
        config = self.current_config()
        config.timeout = 5.0
        client = LMStudioClient(config)
        try:
            client.unload_model(config.model or None)
            self.status.setText("LM Studio unloaded before generation.")
            return True
        except Exception as exc:
            self.status.setText(f"LM Studio unload skipped: {exc}")
            return False
        finally:
            client.close()

    # -- shutdown -------------------------------------------------------
    def shutdown(self):
        if self._closed:
            return
        self._closed = True
        self.timer.stop()
        self.worker.close(1.0)
        self._executor.shutdown(wait=False, cancel_futures=True)

    def closeEvent(self, event):
        self.shutdown()
        super().closeEvent(event)
