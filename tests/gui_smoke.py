"""Exercise the actual native UI and asynchronous export path with no models."""
import sys, tempfile, threading, time
from pathlib import Path
from unittest.mock import patch
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QFileDialog, QTabWidget
from PIL import Image
from fa.app import Studio, STYLE
from fa.model import load_project
app=QApplication([])
app.setStyle("Fusion"); app.setStyleSheet(STYLE)
ui=Studio();ui.show()
for _ in range(4): app.processEvents()
assert ui.current_pixmap and ui.layers.count()==5
assert ui.session and ui.history is ui.session.history
def choose(id_):
    for i in range(ui.layers.count()):
        if ui.layers.item(i).data(Qt.ItemDataRole.UserRole)==id_:
            ui.layers.setCurrentRow(i);return
    raise AssertionError(id_)
choose("title")
before=ui.current_pixmap.toImage()
ui.move_layer(1)
assert ui.current_pixmap.toImage()!=before
assert ui.history.can_undo and ui.session.dirty
ui.undo()
assert ui.current_pixmap.toImage()==before
ui.redo()
assert ui.current_pixmap.toImage()!=before
ui.undo()
ui.scrub.setValue(58);app.processEvents()
assert ui.timeline.frame==58 and ui.current_pixmap.toImage()!=before
ui.aspect.setCurrentIndex(1);app.processEvents()
assert ui.current_pixmap.width()<ui.current_pixmap.height()
assert ui.aspect.count()==4 and ui._preset()=="9:16"
ui.aspect.setCurrentIndex(2);app.processEvents()
assert ui._preset()=="1:1" and ui.current_pixmap.width()==ui.current_pixmap.height()
ui.aspect.setCurrentIndex(3);app.processEvents()
assert ui._preset()=="4:5" and ui.current_pixmap.width()<ui.current_pixmap.height()
ui.aspect.setCurrentIndex(0)
ui.scrub.setValue(30);app.processEvents()
if len(sys.argv)>1: assert ui.grab().save(sys.argv[1])
with tempfile.TemporaryDirectory() as d:
    f=str(Path(d)/"saved.frame.json")
    with patch.object(QFileDialog,"getSaveFileName",return_value=(f,"")): assert ui.save()
    assert load_project(f)["layers"][2]["id"]=="title"
    with patch.object(QFileDialog,"getOpenFileName",return_value=(f,"")): ui.open()
    assert ui.path==f and ui.layers.count()==5
    assert ui.session.path and not ui.session.dirty
    # Snapshot still rendering runs on the worker thread.
    ui.aspect.setCurrentIndex(2);app.processEvents()
    still=Path(d)/"square.png"
    with patch.object(QFileDialog,"getSaveFileName",return_value=(str(still),"")): ui.snapshot()
    timeout=time.monotonic()+30
    while ui.still_thread and time.monotonic()<timeout:
        app.processEvents();time.sleep(.015)
    assert not ui.still_thread and still.is_file()
    with Image.open(still) as saved_still: assert saved_still.size==(1440,1440)
    ui.aspect.setCurrentIndex(0);app.processEvents()
    # New studio panels and viewport controls initialise without error.
    assert ui.gen_panel and ui.gen_panel.tabs.count()==4
    assert ui.gen_panel.backend.count()==3 and ui.gen_panel.jobs_list.count()==0
    assert ui.inspector.blend.count()==6 and len(ui.inspector.effects)==4
    assert ui.repo_panel and ui.repo_panel.repo_filter.count()==12
    assert ui.repo_panel.orientation.count()==4
    assert ui.repo_panel.import_edit and ui.repo_panel.github_button
    assert ui.repo_panel.url_button and callable(ui.repo_panel.project_dir_provider)
    assert ui.gen_panel.video_source.count()==3
    assert ui.gen_panel.video_fit.count()==2 and ui.gen_panel.video_aspect.count()==3
    assert ui.gen_panel.error_banner.isHidden()
    ui.gen_panel._show_error("ComfyUI rejected the workflow (HTTP 400): Node 4 ckpt_name")
    assert not ui.gen_panel.error_banner.isHidden()
    assert "Node 4 ckpt_name" in ui.gen_panel.error_banner.text()
    ui.gen_panel._clear_error(); assert ui.gen_panel.error_banner.isHidden()
    assert ui.llm_panel and ui.llm_panel.workflow.count()==5
    assert ui.llm_panel.unload_before.isChecked()
    assert hasattr(ui.gen_panel,"image_enhance") and hasattr(ui.gen_panel,"video_enhance")
    # Clip enhancement controls exist and stay disabled without a clip result.
    assert ui.gen_panel.enhance_scale.count()==5 and ui.gen_panel.enhance_fps.count()==5
    assert not ui.gen_panel.enhance_button.isEnabled()
    # Canvas-first 3-zone shell: drawer starts closed and leaves >=65% width.
    assert not ui.drawer.isVisible() and not ui._drawer_open
    ui.resize(1380,900); app.processEvents()
    assert ui.viewport.width() >= ui.width()*0.65
    ui.resize(1280,720); app.processEvents()
    assert ui.viewport.width() >= ui.width()*0.65
    ui.resize(1920,1080); app.processEvents()
    assert ui.viewport.width() >= ui.width()*0.65
    ui.resize(1380,900); app.processEvents()
    for name, index in (("layers",0),("assets",1),("generate",2),("llm",3)):
        ui._show_drawer(name); app.processEvents()
        assert ui.drawer.isVisible() and ui.drawer.currentIndex()==index
        assert sum(1 for widget in ui.rail_buttons.values() if widget.isChecked())==1
        assert ui.rail_buttons[name].isChecked()
    ui._show_assets(); assert ui.drawer.currentIndex()==1
    ui._show_generate(); assert ui.drawer.currentIndex()==2
    ui._show_llm(); assert ui.drawer.currentIndex()==3
    ui._hide_drawer(); app.processEvents()
    assert not ui.drawer.isVisible() and not any(
        widget.isChecked() for widget in ui.rail_buttons.values())
    # The inspector is contextual, not a wall of disabled controls.
    choose("title"); app.processEvents()
    assert ui.inspector.content_section.isVisible()
    assert ui.inspector.transform_section.isVisible()
    assert ui.inspector.look_section.isVisible()
    assert not ui.inspector.clip_section.isVisible()
    choose("city"); app.processEvents()
    assert not ui.inspector.content_section.isVisible()
    assert ui.inspector.transform_section.isVisible()
    assert ui.inspector.look_section.isVisible()
    assert not ui.inspector.clip_section.isVisible()
    ui.inspector.set_layer({"name":"Clip","kind":"video","fps":24,
                            "loop_mode":"loop","trim_in":0,"trim_out":None,
                            "effects":{},"generation_metadata":None})
    assert ui.inspector.clip_section.isVisible()
    assert not ui.inspector.content_section.isVisible()
    choose("title")
    from fa.ui import SettingsDialog
    dialog=SettingsDialog(ui.config,ui.repo_manager,ui.repo_panel,ui.llm_panel,ui)
    assert dialog.findChild(QTabWidget).count()==2
    dialog.close()
    assert ui._is_text_input(ui.repo_panel.search_edit)
    assert ui._is_text_input(ui.repo_panel.import_edit)
    assert ui._is_text_input(ui.gen_panel.image_prompt)
    assert ui._is_text_input(ui.gen_panel.image_steps)
    assert not ui._is_text_input(ui.viewport)
    # Real key events inside text/spin widgets must never reach the canvas.
    focus_layers=len(ui.project["layers"])
    for field in (ui.gen_panel.image_prompt,ui.repo_panel.search_edit,
                  ui.gen_panel.image_steps):
        field.setFocus();app.processEvents()
        QTest.keyClick(field,Qt.Key.Key_Delete)
        QTest.keyClick(field,Qt.Key.Key_Left)
        app.processEvents()
        assert len(ui.project["layers"])==focus_layers
    # Scene direction receives the current stage aspect.
    ui.aspect.setCurrentIndex(1); app.processEvents()
    ui.llm_panel.set_project(ui.project, ui._preset())
    assert ui.llm_panel._scene_project()["aspect"]=="9:16"
    calls=[]
    ui.llm_panel._start=lambda workflow,payload: (calls.append((workflow,payload)), None)[1]
    ui.llm_panel.scene_director()
    assert calls[-1][0]=="scene_director"
    assert calls[-1][1]["project"]["aspect"]=="9:16"
    ui.aspect.setCurrentIndex(0); app.processEvents()
    ui.gen_panel.image_prompt.setPlainText("storm city")
    ui.gen_panel.enhanceRequested.emit("t2i")
    assert calls[-1][0]=="prompt_enhancer" and calls[-1][1]["mode"]=="image"
    ui.llm_panel.promptReady.emit("A storm city","blur")
    assert ui.gen_panel.image_prompt.toPlainText()=="A storm city"
    choose("title")
    assert ui.inspector.copy_button.isEnabled()
    ui.inspector.copyRequested.emit("short title")
    assert calls[-1][0]=="title_copy"
    ui.llm_panel.copyReady.emit("NEW TITLE")
    assert ui.active().get("text")=="NEW TITLE"
    ui.repo_panel.search_edit.setText("neon station")
    ui.repo_panel._request_keywords()
    assert calls[-1][0]=="repo_query"
    ui.repo_panel.search=lambda: None
    ui.llm_panel.queriesReady.emit(["neon station"])
    assert ui.repo_panel.search_edit.text()=="neon station"
    unloads=[]
    ui.llm_panel.unload_for_generation=lambda: unloads.append(True) or True
    ui.llm_panel.unload_before.setChecked(True)
    ui._pre_generate("t2i")
    assert unloads==[True]
    ui.viewport.set_guides("thirds",True); ui.viewport.set_guides("center",True)
    ui.viewport.set_guides("safe",True)
    ui.zoom_100(); ui.fit_view(); app.processEvents()
    choose("truss")
    ui.set_lock("truss",True)
    assert any(l["id"]=="truss" and l.get("locked") for l in ui.project["layers"])
    ui.set_lock("truss",False)
    ui.change_group(["truss"])
    assert any(l["kind"]=="group" for l in ui.project["layers"])
    ui.undo()
    assert not any(l["kind"]=="group" for l in ui.project["layers"])
    assert ui._canvas_png() and ui._layer_png()
    with tempfile.TemporaryDirectory() as gen_dir:
        gen_path=Path(gen_dir)/"generated.png"
        Image.new("RGB",(16,16),(1,2,3)).save(gen_path)
        before_count=ui.layers.count()
        ui.insert_generated([str(gen_path)],{"engine":"test","prompt":"smoke"})
        assert ui.layers.count()==before_count+1
        assert ui.project["layers"][-1]["generation_metadata"]["engine"]=="test"
        ui.undo()
        assert ui.layers.count()==before_count
    # A repository asset goes to the I2V source without adding a layer.
    from fa.contracts import RemoteAsset
    with tempfile.TemporaryDirectory() as repo_dir:
        repo_image=Path(repo_dir)/"harbour.png"
        Image.new("RGB",(640,360),(30,60,90)).save(repo_image)
        repo_asset=RemoteAsset(id="loc:1",source="loc",title="Harbour",
                               full_url="https://x/harbour.jpg")
        layers_before=ui.layers.count()
        with patch.object(ui.repo_manager,"download_to_project",return_value=repo_image):
            ui.repo_panel.i2vRequested.emit(repo_asset)
        assert ui.layers.count()==layers_before
        assert ui.gen_panel._i2v_source==str(repo_image)
        assert ui.gen_panel.tabs.currentIndex()==1
        assert ui.gen_panel.video_mode.currentIndex()==1
        assert ui.gen_panel.video_source.currentData()=="imported"
        assert ui.gen_panel.video_source_preview.pixmap() is not None
        ui.gen_panel.clear_i2v_source()
        assert ui.gen_panel._i2v_source is None
    # Keyframes: add two keys through the inspector, then undo each edit.
    choose("truss")
    ui.scrub.setValue(0)
    ui.inspector.set_time(0.0)
    ui.inspector._add_key("x")
    assert len(ui.active()["keyframes"]["x"])==1
    # The timeline key track mirrors the active property track.
    assert not ui.keytrack.isHidden() and ui.keytrack.prop=="x"
    assert len(ui.keytrack.keys())>=0 and ui.camera_keys_button.isEnabled()
    ui.inspector.motion_time.setValue(0.5)
    ui.inspector.motion_value.setValue(0.4)
    ui.inspector._apply_motion_key()
    track=ui.active()["keyframes"]["x"]
    assert len(track)==2 and track[1]["t"]==0.5 and track[1]["v"]==0.4
    assert ui.inspector.motion_list.count()==2
    ui.scrub.setValue(round(0.25*ui.project["fps"]))
    app.processEvents()
    ui.undo()
    assert len(ui.active()["keyframes"]["x"])==1
    ui.undo()
    assert not ui.active().get("keyframes")
    assert not ui.keytrack.isVisible() or not ui.keytrack.keys()
    # Playback runs on the wall clock and stops cleanly.
    ui.scrub.setValue(0)
    ui.toggle_play(); app.processEvents(); assert ui.timer.isActive()
    ui.pause(); assert not ui.timer.isActive()
    ui.gen_panel.refresh_jobs(); app.processEvents()
    ui.project["duration"]=.25
    output=Path(d)/"from-ui.mp4"
    ui.start_export(str(output),(320,180))
    timeout=time.monotonic()+20
    while ui.thread and time.monotonic()<timeout:app.processEvents();time.sleep(.015)
    assert not ui.thread and output.stat().st_size>300
ui.dirty=False
ui.close();app.processEvents()
assert ui.gen_queue._closed
assert not any(worker.is_alive() for worker in ui.gen_queue._workers)
_leak_deadline=time.monotonic()+5
while time.monotonic()<_leak_deadline:
    _leaked=[t.name for t in threading.enumerate()
             if t is not threading.main_thread() and not t.daemon]
    if not _leaked:
        break
    app.processEvents();time.sleep(.02)
assert not [t.name for t in threading.enumerate()
            if t is not threading.main_thread() and not t.daemon]
print("PASS: native UI, shared history, layer ordering, presets, still/video export, project save/reopen")
