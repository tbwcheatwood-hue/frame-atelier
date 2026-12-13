"""Exercise the actual native UI and asynchronous export path with no models."""
import sys, tempfile, time
from pathlib import Path
from unittest.mock import patch
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QFileDialog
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
    assert ui.repo_panel and ui.repo_panel.repo_filter.count()==8
    assert ui.repo_panel.orientation.count()==4
    assert ui.llm_panel and ui.llm_panel.workflow.count()==5
    assert ui.llm_panel.unload_before.isChecked()
    assert hasattr(ui.gen_panel,"image_enhance") and hasattr(ui.gen_panel,"video_enhance")
    assert ui.toolbar.assets and ui.toolbar.llm
    ui._show_assets(); ui._show_llm(); app.processEvents()
    assert not ui.repo_dock.isHidden() and not ui.llm_dock.isHidden()
    calls=[]
    ui.llm_panel._start=lambda workflow,payload: (calls.append((workflow,payload)), None)[1]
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
    ui.gen_panel.refresh_jobs(); app.processEvents()
    ui.project["duration"]=.25
    output=Path(d)/"from-ui.mp4"
    ui.start_export(str(output),(320,180))
    timeout=time.monotonic()+20
    while ui.thread and time.monotonic()<timeout:app.processEvents();time.sleep(.015)
    assert not ui.thread and output.stat().st_size>300
ui.dirty=False
ui.close()
print("PASS: native UI, shared history, layer ordering, presets, still/video export, project save/reopen")
