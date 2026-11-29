"""Run with python3 tests/whiteboard.py under a display (or xvfb-run)."""
import io
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import time
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
temp = TemporaryDirectory()
home = Path(temp.name)
os.environ["INKPAD_HOME"] = str(home)

from inkpad.__main__ import App  # configure GI versions before constructing a canvas
import cairo
from gi.repository import GLib, Gtk
from inkpad import model
from inkpad.board_performance import BoardOverview, save_job
from inkpad.canvas import Canvas
from inkpad.window import Window


def pen(x, y):
    return model.Stroke("ball", (0.2, 0.3, 0.4), 2, [(x, y, 0.4), (x + 16, y + 8, 0.8)])


def draw(canvas, n):
    x, y = 120 + n % 20, 80 + n % 30
    canvas._down(x, y, 0.4, False)
    assert canvas._op is not None
    for j in range(1, 9):
        canvas._move(x + 2 * j, y + j, 0.4 + j * 0.04)
    canvas.do_snapshot(Gtk.Snapshot())
    canvas._up(x + 16, y + 8)


doc = model.Document({"board": True})
page, = doc.pages
doc.add_items(page, [pen(i % 25 * 32, i // 25 * 20) for i in range(650)])
tape = model.Stroke("tape", (1, 0.9, 0.1), 10, [(0, 0, 0.5)])
png = io.BytesIO()
cairo.ImageSurface(cairo.FORMAT_ARGB32, 4, 4).write_to_png(png)
doc.add_items(page, [tape, model.Image(40, 60, 30, 20, png.getvalue()),
                     model.Text(80, 30, "test", 14, (0, 0, 0))])
overview = BoardOverview()
doc.listeners.append(overview.changed)
overview.refresh(page)
initial = set(overview.cells)
extra = pen(-10000, -5000)
with patch.object(page.items[0], "polyline", side_effect=AssertionError("Rescanned old ink")):
    doc.add_items(page, [extra])
    overview.refresh(page)
    doc.touch()
    overview.refresh(page)
assert overview.box == model.page_box(page)
doc.undo()
overview.refresh(page)
assert overview.cells == initial
doc.redo()
overview.refresh(page)
assert overview.box == model.page_box(page)
before_erase = list(page.items)
page.items[-1] = pen(-500, 310)
doc.push_diff(page, before_erase)  # eraser can announce only a revision, keeping the same count
overview.refresh(page)
fresh = BoardOverview()
fresh.refresh(page)
assert (fresh.box, fresh.cells) == (overview.box, overview.cells)

doc.path = str(home / "generated-board.inkpad")
reference = doc.snapshot()
deferred = save_job(doc)
tape.open = True
doc.add_items(page, [pen(49, 60)])
assert deferred() == reference
assert save_job(doc)() == doc.snapshot()
canvas = Canvas()
canvas.set_document(doc)
canvas.allocate(800, 600, -1, None)
canvas.do_snapshot(Gtk.Snapshot())
win = SimpleNamespace(doc=doc, canvas=canvas, _save_thread=None, _save_timer=0,
                      _relocate=lambda d: True, _absorb=lambda d: True,
                      toast=lambda msg: errors.append(msg))
errors = []
def finish():
    thread = win._save_thread
    thread.join(30)
    assert not thread.is_alive()
    loop = GLib.MainContext.default()
    deadline = time.monotonic() + 5
    while win._save_thread and time.monotonic() < deadline:
        loop.iteration(False)
    assert not errors and win._save_thread is None

count, revision = len(page.items), doc.rev
Window._autosave(win)
for n in range(20):
    draw(canvas, n)
finish()
assert len(model.Document.load(doc.path).pages[0].items) == count
assert doc.saved_rev == revision and doc.modified
Window._autosave(win)
finish()
assert not doc.modified
reopened = model.Document.load(doc.path)
assert len(reopened.pages[0].items) == count + 20
assert reopened.snapshot()['pages'] == doc.snapshot()['pages']
assert reopened.snapshot()['images'] == [png.getvalue()]
print("Verified whiteboard drawing during autosave, overview updates, undo/redo and reopening")

# Visit negative coordinates, pan away and back, edit across a tile boundary,
# then compare the actual cached pixels against a complete fresh rendering.
from inkpad.board_tiles import TILE, ItemIndex
from inkpad.geom import intersects
from inkpad import gdrive

board = model.Document({"board": True, "paper": "grid"})
sheet, = board.pages
board.add_items(sheet, [pen(-8, 120), pen(250, 120), pen(260, 270)])
canvas.set_document(board)
canvas.center_at(0, 250, 180)

def frame():
    for _ in range(300):
        canvas.do_snapshot(Gtk.Snapshot())
        tiles = canvas._board_tiles
        if not tiles.tick:
            return
        # Offscreen canvases have no real frame clock. Advance it explicitly.
        canvas.remove_tick_callback(tiles.tick)
        tiles.tick = 0
    raise AssertionError("tile refinement never completed")

def check_tile(key):
    tiles = canvas._board_tiles
    tile = tiles.tiles[key]
    sx, sy = tiles.scale[0] / sheet.w, tiles.scale[1] / sheet.h
    surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, TILE, TILE)
    cr = cairo.Context(surface)
    cr.translate(-key[0] * TILE, -key[1] * TILE)
    cr.scale(sx, sy)
    model.draw_paper(cr, sheet, tile.box)
    model.ink_on(sheet)
    for item in sheet.items:
        if not (canvas._hidden and id(item) in canvas._hidden):
            item.draw(cr)
    surface.flush()
    tile.surface.flush()
    assert bytes(surface.get_data()) == bytes(tile.surface.get_data())

frame()
key = (0, 0)
check_tile(key)
retained = canvas._board_tiles.tiles[key].texture
canvas.center_at(0, 900, 180)
frame()
canvas.center_at(0, 250, 180)
frame()
assert canvas._board_tiles.tiles[key].texture is retained
boundary = pen(246, 110)
board.add_items(sheet, [boundary])
frame()
for k in [(0, 0), (1, 0), (-1, 0)]:
    check_tile(k)
board.undo()
frame()
check_tile(key)
board.redo()
frame()
check_tile(key)
canvas._hidden = {id(boundary)}
canvas._repaint_page(sheet, boundary.bbox)
frame()
check_tile(key)
canvas._hidden = None
canvas._repaint_page(sheet, boundary.bbox)
frame()
check_tile(key)
before = list(sheet.items)
sheet.items = [s for s in before if s is not boundary]
canvas._repaint_page(sheet, boundary.bbox)
board.push_diff(sheet, before)
frame()
check_tile(key)
canvas._render_zoom = canvas.zoom = 1.25
canvas.center_at(0, 250, 180)
frame()
check_tile(key)

# Bound spatial indexing for oversized and negative-coordinate objects,
# and retain the document's paint order regardless of bucket order.
large = model.Shape('line', -40000, -40000, 40000, 40000, (1,0,0), 3)
objects = [pen(-300, -250), large, pen(-20, 0)]
index = ItemIndex(objects)
for box in [(-300,-251,10,10), (-1,-1,1,1), large.bbox]:
    assert [i for i in index.query(box) if intersects(i.bbox, box)] == [
        i for i in objects if intersects(i.bbox, box)]

# Quiet sync requests coalesce and yield to both input and an unfinished save.
# No credentials or network are needed to exercise the scheduling path.
from unittest.mock import Mock
request = Mock()
sync_state = SimpleNamespace(_sync_busy=False, _quiet_pending=None, in_editor=lambda: True,
                             doc=doc, canvas=canvas, _save_thread=object(), _save_timer=0,
                             get_application=lambda: True, sync_now=request)
with patch.object(gdrive, 'connected', return_value=True), patch.object(GLib, 'timeout_add') as later:
    Window.sync_now(sync_state, True, True)
    Window.sync_now(sync_state, True, False)
    assert later.call_count == 1
    retry = later.call_args.args[1]
    assert retry() is False and sync_state._quiet_pending is None
    request.assert_called_once_with(True, False)
print("Verified pan reuse, layered tile pixels, edits, zoom, and nonblocking sync scheduling")

# A mixed PDF/board archive with images, tombstones, and cached ink.
import json
import threading
from inkpad import board_tiles
from unittest.mock import Mock

pdf_sink = io.BytesIO()
pdf_surf = cairo.PDFSurface(pdf_sink, 72, 72)
cairo.Context(pdf_surf).show_page()
pdf_surf.finish()
mixed = model.Document({"board": True})
p = mixed.pages[0]
mixed.pages.extend(model.Document.pdf_pages(pdf_sink.getvalue()))
mixed.add_items(p, [pen(i, 20) for i in range(600)] + [model.Image(0, 0, 3, 3, png.getvalue())])
p.gone.update(str(i) for i in range(2088))
mixed.save(str(home / "mixed.inkpad"))
mixed = model.Document.load(mixed.path)
p = mixed.pages[0]
old_json = p.items[0].save_view()._save_json
p.items[0].color = (.2, .7, .4)
p.items[0].pts.append((123, 2, .4))
p.items[0].update_bbox()
assert p.items[0].save_view()._save_json != old_json
mixed.add_items(p, [pen(15, 14)])
job = save_job(mixed)
with patch.object(model.Stroke, 'to_json', side_effect=AssertionError('encoded unchanged ink')):
    snap = job()
assert snap == mixed.snapshot()
p.gone.remove("2")
p.gone.add("different")
assert json.loads(p.gone_json()) == sorted(p.gone)
# A completed save must never reinstate a thumbnail of an older drawing.
errors.clear()
win.doc, win.canvas = mixed, canvas
win._save_thread = None
mixed.add_items(p, [pen(42, 11)])
Window._autosave(win)
mixed.add_items(p, [pen(43, 11)])
finish()
assert mixed._cover is None
Window._autosave(win)
finish()
assert mixed._cover and mixed._cover_key == mixed.cover_key()
cached = mixed._cover
mixed.add_items(mixed.pages[1], [pen(1, 4)])
with patch.object(model, 'page_surface', side_effect=AssertionError('redrew an unchanged cover')):
    assert save_job(mixed)()['cover'] == cached

# Drive-delivered files are decoded off-thread. A local edit during a merge
# must cause reconciliation to restart from the latest revision.
local = mixed
remote = model.Document.load(mixed.path)
remote.add_items(remote.pages[0], [pen(1400, 90)])
remote.save()
local.add_items(p, [pen(1500, 90)])
remote_id = remote.pages[0].items[-1].id
callbacks = []
state = SimpleNamespace(doc=local, canvas=SimpleNamespace(_op=None), _incoming=None,
                        _save_thread=None, in_editor=lambda: True, _schedule_save=lambda: None,
                        toast=errors.append, _background=lambda op, done: callbacks.append((op, done)))
state._read_document = lambda path, done: Window._read_document(state, path, done)
assert Window._absorb(state, local) is False
op, done = callbacks.pop()
fresh = op()
done(fresh, None)
op, done = callbacks.pop()
result = op()
local.add_items(p, [pen(1600, 90)])
latest_id = p.items[-1].id
done(result, None)
op, done = callbacks.pop()
done(op(), None)
assert not callbacks and not errors
assert {latest_id, remote_id} <= {x.id for x in local.pages[0].items}
assert local.sign == model.file_sign(local.path)
# Opening a second file supersedes the first even when reads finish out of order.
reads, opened = [], []
opener = SimpleNamespace(_prune_tabs=lambda: None, tabs=[], get_application=lambda: True,
                         _read_document=lambda path, done: reads.append(done), _open_tab=opened.append)
Window.open_notebook(opener, "first")
Window.open_notebook(opener, "second")
reads[0](local, None)
reads[1](remote, None)
assert len(opened) == 1 and opened[0]['doc'] is remote
main_id = threading.get_ident()
ids, delivered = [], []
Window._background(lambda: ids.append(threading.get_ident()), lambda *args: delivered.append(threading.get_ident()))
deadline = time.monotonic() + 5
while not delivered and time.monotonic() < deadline:
    GLib.MainContext.default().iteration(False)
assert ids[0] != main_id and delivered == [main_id]

# Simulate a busy frame clock, append while work is in flight, then undo.
canvas.set_document(board)
canvas.allocate(800, 600, -1, None)
canvas.zoom = canvas._render_zoom = .5
canvas.center_at(0, 180, 180)
board.add_items(sheet, [pen(i % 12 + 40, i % 11 + 40) for i in range(150)])
clock = iter(i * .0008 for i in range(10000))
with patch.object(board_tiles, 'monotonic', side_effect=lambda: next(clock)):
    canvas.do_snapshot(Gtk.Snapshot())
tiles = canvas._board_tiles
assert tiles.tick and any(t.pending is not None for t in tiles.tiles.values())
board.add_items(sheet, [pen(44, 51)])
frame()
check_tile((0, 0))
old_tiles = dict(tiles.tiles)
tiles.dirty(None)
assert not tiles.tiles
with patch.object(board_tiles, 'monotonic', side_effect=lambda: next(clock)):
    canvas.do_snapshot(Gtk.Snapshot())
board.undo()
frame()
check_tile((0, 0))
canvas._dev = 2
tiles.snapshot(canvas, Gtk.Snapshot(), 0)
assert tiles.scale == canvas._full_size(sheet) and all(t is not tiles.tiles.get(k) for k,t in old_tiles.items())
# A cancelled touch spanning an activation must not move the canvas.
canvas.window_focus_changed(False)
canvas._touch('begin', 1, 60, 60)
assert 1 not in canvas._touches
canvas._touch('cancel', 1, 60, 60)
canvas.window_focus_changed(True)
xy = tuple(canvas._bo)
canvas._touch('begin', 2, 60, 60)
canvas._touch('update', 2, 170, 190)
canvas._touch('cancel', 2, 170, 190)
assert tuple(canvas._bo) == xy
print('Verified mixed PDF autosave, stroke and tombstone caches, cover generations, live merge races, progressive tiles, DPI and focus')


if os.name == 'nt':
    import ctypes
    from ctypes import wintypes
    kernel = ctypes.windll.kernel32
    kernel.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                   ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    kernel.CreateFileW.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    target = str(home / 'locked.inkpad')
    local.save(target)
    local.add_items(local.pages[0], [pen(5, 5)])
    signature = local.sign
    data = local.snapshot()
    handle = kernel.CreateFileW(target, 0x80000000, 3, None, 3, 0, None)
    assert handle != ctypes.c_void_p(-1).value
    outcome = []
    def write():
        outcome.append(model.Document.write_autosave(target, data, signature))
    writer = threading.Thread(target=write)
    try:
        writer.start()
        time.sleep(.09)
        assert writer.is_alive()
    finally:
        kernel.CloseHandle(handle)
    writer.join(5)
    assert len(outcome) == 1 and outcome[0] == model.file_sign(target)
    assert model.Document.load(target).pages[0].items[-1].id == local.pages[0].items[-1].id
    print('Verified autosave across a real Win32 file-sharing violation')

canvas._focus_guard_until = 0
with patch.object(GLib, 'get_monotonic_time', return_value=1_000_000):
    canvas._touch('begin', 10, 35, 30, broad=True)
with patch.object(GLib, 'get_monotonic_time', return_value=1_110_000):
    canvas._touch('update', 10, 140, 110)
    canvas._touch('cancel', 10, 140, 110)
assert tuple(canvas._bo) == xy and not canvas._uncertain and not canvas._touches
