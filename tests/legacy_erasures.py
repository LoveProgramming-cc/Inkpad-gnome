"""End-to-end regression for a tablet saving only the greatest 20,000 deletion IDs."""
import copy
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
from zipfile import ZipFile, ZIP_DEFLATED


class Cloud:
    def __init__(self):
        self.index = None
        self.archive = None
        self.uploads = 0

    def root(self):
        return 'root'

    def find(self, name, parent):
        return 'index' if self.index else None

    def children(self, parent):
        return []

    def get_json(self, key):
        return copy.deepcopy(self.index)

    def put_json(self, name, index, parent, key=None):
        self.index = copy.deepcopy(index)
        return 'index'

    def upload(self, path, name, parent, key=None):
        self.archive = Path(path).read_bytes()
        self.uploads += 1
        return 'book', hashlib.md5(self.archive).hexdigest()

    def download(self, key, dest):
        Path(dest).write_bytes(self.archive)


def run(folder, dirty=False, sample=None):
    from inkpad import gdrive
    from inkpad.model import Document, Stroke, item_id
    library = folder / 'library'
    library.mkdir(parents=True)
    path = library / 'test.inkpad'
    blue = [0.29, 0.62, 0.96]
    if sample is None:
        doc = Document()
        page = doc.pages[0]
        for index, color in enumerate((blue, [0, 0, 0])):
            stroke = Stroke('ball', color, 2, [(1, 1, .5), (10, 8, .5)])
            stroke.id = f'{index + 1:016x}'
            doc.add_items(page, [stroke])
        page.gone.update(f'{n:016x}' for n in range(100, 20101))
        doc.save(str(path))
        number = 0
    else:
        path.write_bytes(Path(sample).read_bytes())
        number = 11
    cloud = Cloud()
    def sync():
        return gdrive.sync(str(library), cloud, thorough=False)
    assert sync()['up'] == 1
    remote = folder / 'remote.inkpad'
    remote.write_bytes(cloud.archive)
    tablet = folder / 'tablet.inkpad'
    with ZipFile(remote) as src, ZipFile(tablet, 'w', ZIP_DEFLATED) as dst:
        meta = json.loads(src.read('document.json'))
        key = 'pages/' + meta['pages'][number]['id'] + '.json'
        for name in src.namelist():
            data = src.read(name)
            if name == key:
                page = json.loads(data)
                erased = {s['id'] for s in page['items'] if s.get('c') == blue and s['k'] == 's'}
                page['items'] = [s for s in page['items'] if s['id'] not in erased]
                complete = set(page['gone']) | erased
                page['gone'] = sorted(complete)[-20000:]  # Android Document.snapshot / lastSorted
                lost = erased - set(page['gone'])
                assert lost
                data = json.dumps(page).encode()
            dst.writestr(name, data)
    cloud.archive = tablet.read_bytes()
    cloud.index['items'][meta['id']]['md5'] = hashlib.md5(cloud.archive).hexdigest()
    if dirty:
        doc = Document.load(str(path))
        doc.add_items(doc.pages[number], [Stroke('ball', [0, 1, 0], 1, [(0, 0, .5), (2, 3, .8)])])
        doc.save()
    before = path.read_bytes()
    if dirty:
        for _ in range(2):
            try:
                sync()
            except gdrive.DriveError:
                pass
            else:
                raise AssertionError("Ambiguous concurrent editing must preserve both versions")
            assert path.read_bytes() == before and cloud.archive == tablet.read_bytes()
    else:
        result = sync()
        doc = Document.load(str(path))
        live = {item_id(s) for s in doc.pages[number].items}
        print(f'{len(erased)} erased; {len(lost)} missing deletion IDs; {len(live & erased)} returned', flush=True)
        assert live == {s['id'] for s in page['items']}
        assert (result['down'], result['up']) == (1, 0)
        recovery, = (library / '.sync-recovery').glob('*.inkpad')
        assert recovery.read_bytes() == before
        followup = sync()
        assert not any(followup[k] for k in ('up', 'down', 'merged'))
    assert cloud.uploads == 1


if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    with tempfile.TemporaryDirectory() as work:
        os.environ['INKPAD_HOME'] = str(Path(work) / 'profile')
        run(Path(work) / 'unchanged')
        run(Path(work) / 'edited', dirty=True)
