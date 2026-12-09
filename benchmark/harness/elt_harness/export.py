"""elt-public-export-v1: one immutable, content-addressed directory per checkpoint.

The standard fixes where a candidate finds things and how it knows what is
visible; it does not fix the payload format of the deliveries themselves.
Payload directories are symlinked, never copied, so publishing is cheap.
"""
from pathlib import Path
import hashlib
import json
import os
import shutil

FORMAT = 'elt-public-export-v1'
PROTOCOLS = ('file_drop', 'relational_snapshot', 'paginated_api', 'paginated_lookup', 'cdc', 'event_stream',
             'batch_stream', 'append_feed', 'document_collection', 'service')


def sha(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as f:
        for block in iter(lambda: f.read(1 << 20), b''):
            h.update(block)
    return h.hexdigest()


def sha_bytes(data):
    return hashlib.sha256(data).hexdigest()


def canonical(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + '\n').encode()


def _put(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name('.' + path.name + '.partial')
    tmp.write_bytes(data)
    tmp.replace(path)


def _link(path, target):
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_symlink() or path.exists():
        if path.is_symlink() and os.readlink(path) == str(target):
            return
        path.unlink() if not path.is_dir() or path.is_symlink() else shutil.rmtree(path)
    path.symlink_to(target)


def unit(unit_id, stream, checkpoint, label, protocol, files=(), schema_id=None, record_count=None, cursor=None, **extra):
    """Normalized source unit. `files` are (relative_path, sha256, bytes) within sources/."""
    if protocol not in PROTOCOLS:
        raise ValueError('Unknown source protocol: ' + str(protocol))
    return {'unit_id': unit_id, 'stream': stream, 'checkpoint': checkpoint, 'checkpoint_label': str(label),
            'protocol': protocol, 'schema_id': schema_id, 'record_count': record_count, 'cursor': cursor,
            'files': [{'path': p, 'sha256': s, 'bytes': b} for p, s, b in files], **extra}


def notice(authorization_id, rule_id, issued_checkpoint, instruction_sha256, instruction_path,
           scope=None, mapping_id=None, selection_kind=None, **extra):
    return {'authorization_id': authorization_id, 'rule_id': rule_id, 'scope': scope, 'mapping_id': mapping_id,
            'issued_checkpoint': issued_checkpoint, 'instruction_sha256': instruction_sha256,
            'instruction_path': instruction_path, 'selection_kind': selection_kind, **extra}


def write(root, *, episode_id, checkpoint, checkpoint_index, label, source_complete, publication_id,
          source_semantics, instruction, contracts, units, deliveries=None, schemas=None, services=None,
          notices=(), notice_files=None, owner_channel='', extra=None):
    """Write or refresh `root` as a standard export. Returns the checkpoint document.

    instruction: path to a file; contracts/deliveries/schemas: directories (symlinked);
    units: list from `unit()`; services: dict for service-backed sources or None;
    notices: list from `notice()`; notice_files: {name: source path} symlinked under notices/;
    owner_channel: markdown text.
    """
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    _link(root / 'instruction.md', Path(instruction).resolve())
    _link(root / 'contracts', Path(contracts).resolve())
    contracts_manifest = {'files': {str(p.relative_to(contracts)): sha(p)
                                    for p in sorted(Path(contracts).rglob('*')) if p.is_file()}}
    sources = root / 'sources'
    sources.mkdir(exist_ok=True)
    if deliveries is not None:
        _link(sources / 'deliveries', Path(deliveries).resolve())
    if schemas is not None:
        _link(root / 'schemas', Path(schemas).resolve())
    manifest = {'format': FORMAT + '/sources', 'source_semantics': source_semantics,
                'visible_through': label, 'units': list(units)}
    manifest_bytes = canonical(manifest)
    _put(sources / 'manifest.json', manifest_bytes)
    if services is not None:
        _put(sources / 'services.json', canonical({'format': FORMAT + '/services', **services}))
    index = {'format': FORMAT + '/notices', 'issued_through': label, 'notices': list(notices)}
    index_bytes = canonical(index)
    _put(root / 'notices' / 'index.json', index_bytes)
    for name, source in (notice_files or {}).items():
        _link(root / 'notices' / name, Path(source).resolve())
    _put(root / 'owner_channel.md', owner_channel.encode())
    doc = {'format': 'elt-checkpoint-v1', 'episode_id': episode_id, 'checkpoint': checkpoint,
           'checkpoint_index': checkpoint_index, 'label': str(label), 'source_complete': bool(source_complete),
           'sources_manifest_sha256': sha_bytes(manifest_bytes),
           'contracts_manifest_sha256': sha_bytes(canonical(contracts_manifest)),
           'notices_index_sha256': sha_bytes(index_bytes), 'publication_id': publication_id,
           'source_semantics': source_semantics,
           'authority': 'SOURCE_DELIVERY_ONLY_NOT_POLICY_OR_PUBLICATION_AUTHORITY', **(extra or {})}
    _put(root / 'checkpoint.json', canonical(doc))
    return doc


def read(root):
    root = Path(root)
    return {'checkpoint': json.loads((root / 'checkpoint.json').read_text()),
            'sources': json.loads((root / 'sources' / 'manifest.json').read_text()),
            'notices': json.loads((root / 'notices' / 'index.json').read_text())}
