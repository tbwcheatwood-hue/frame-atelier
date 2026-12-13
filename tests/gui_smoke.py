"""Exercise the actual native UI and asynchronous export path with no models."""
import sys, tempfile, time
from pathlib import Path
from unittest.mock import patch
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QFileDialog
from fa.app import Studio, STYLE
from fa.model import load_project
app=QApplication([])
app.setStyle("Fusion"); app.setStyleSheet(STYLE)
ui=Studio();ui.show()
for _ in range(4): app.processEvents()
assert ui.current_pixmap and ui.layers.count()==5
def choose(id_):
    for i in range(ui.layers.count()):
        if ui.layers.item(i).data(Qt.ItemDataRole.UserRole)==id_:
            ui.layers.setCurrentRow(i);return
    raise AssertionError(id_)
choose("title")
before=ui.current_pixmap.toImage()
ui.move_layer(1)
assert ui.current_pixmap.toImage()!=before
ui.undo()
assert ui.current_pixmap.toImage()==before
ui.redo()
assert ui.current_pixmap.toImage()!=before
ui.undo()
ui.scrub.setValue(58);app.processEvents()
assert ui.timeline.frame==58 and ui.current_pixmap.toImage()!=before
ui.aspect.setCurrentIndex(1);app.processEvents()
assert ui.current_pixmap.width()<ui.current_pixmap.height()
ui.aspect.setCurrentIndex(0)
ui.scrub.setValue(30);app.processEvents()
if len(sys.argv)>1: assert ui.grab().save(sys.argv[1])
with tempfile.TemporaryDirectory() as d:
    f=str(Path(d)/"saved.frame.json")
    with patch.object(QFileDialog,"getSaveFileName",return_value=(f,"")): assert ui.save()
    assert load_project(f)["layers"][2]["id"]=="title"
    with patch.object(QFileDialog,"getOpenFileName",return_value=(f,"")): ui.open()
    assert ui.path==f and ui.layers.count()==5
    ui.project["duration"]=.25
    output=Path(d)/"from-ui.mp4"
    ui.start_export(str(output),(320,180))
    timeout=time.monotonic()+20
    while ui.thread and time.monotonic()<timeout:app.processEvents();time.sleep(.015)
    assert not ui.thread and output.stat().st_size>300
ui.close()
print("PASS: native UI, editable layer ordering, undo/redo, scrubbing, portrait, project save/reopen, async MP4 export")
