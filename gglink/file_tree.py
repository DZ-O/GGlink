import os
import stat
import unicodedata
from contextlib import contextmanager
from pathlib import Path

from . import wire


MAX_SELECTION = 250
MAX_TREE_ENTRIES = 10_000
MAX_TREE_DEPTH = 64
MAX_FILE_SIZE = 2**44
BLOCK = 256 * 1024
BAD_NAME_CHARACTERS = set('/\\<>:"|?*')
DEVICE_NAMES = {'CON', 'PRN', 'AUX', 'NUL', *(f'COM{i}' for i in range(1, 10)),
                *(f'LPT{i}' for i in range(1, 10))}
TREE_DEVICE_NAMES = DEVICE_NAMES | {'CONIN$', 'CONOUT$', *(f'{part}{i}' for part in ('COM', 'LPT') for i in '¹²³')}


class InvalidSelection(ValueError):
    pass


def _clean_name(name):
    return ''.join('_' if char in BAD_NAME_CHARACTERS or ord(char) < 32 else char for char in name)


def portable_name(name, index):
    name = _clean_name(name).strip().rstrip('.')[:150]
    if not name or name.partition('.')[0].upper() in DEVICE_NAMES:
        name = '_' + (name or f'文件{index + 1}')
    return name


def is_reparse_point(info):
    return bool(getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def selection_stat(path):
    info = path.lstat()
    if is_reparse_point(info) or not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode)):
        raise InvalidSelection('复制内容包含符号链接、重解析点或特殊文件，请重新选择。')
    return info


def _file_identity(info):
    return info.st_dev, info.st_ino, stat.S_IFMT(info.st_mode), info.st_size, info.st_mtime_ns


def _snapshot(info):
    return _file_identity(info), info.st_ctime_ns


def check_source(path, expected):
    if _snapshot(selection_stat(path)) != _snapshot(expected):
        raise InvalidSelection('源文件夹内容已变化，请重新复制。')


@contextmanager
def open_source(path, expected):
    check_source(path, expected)
    flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0) | getattr(os, 'O_BINARY', 0)
    with os.fdopen(os.open(path, flags), 'rb') as origin:
        opened = os.fstat(origin.fileno())
        # Windows 的路径与文件描述符可能为 ctime 返回不同类型的时间。
        if _file_identity(opened) != _file_identity(expected):
            raise InvalidSelection('源文件夹内容已变化，请重新复制。')
        check_source(path, expected)
        yield origin
        if _snapshot(os.fstat(origin.fileno())) != _snapshot(opened):
            raise InvalidSelection('源文件夹内容已变化，请重新复制。')


def scan(roots, *, require_directory=True, check=None):
    entries = []
    snapshots = []

    def visit(path, info, parent, depth):
        if check is not None:
            check()
        if len(entries) >= MAX_TREE_ENTRIES or depth > MAX_TREE_DEPTH:
            raise InvalidSelection('文件夹内容过多或嵌套过深，请分批复制。')
        index = len(entries)
        directory = stat.S_ISDIR(info.st_mode)
        entries.append({'name': path.name, 'size': 0 if directory else info.st_size,
                        'directory': directory, 'parent': parent})
        snapshots.append((path, info))
        if directory:
            with os.scandir(path) as children:
                for child in children:
                    child_path = Path(child.path)
                    visit(child_path, selection_stat(child_path), index, depth + 1)
            check_source(path, info)

    for path, info in roots:
        check_source(path, info)
        visit(path, info, None, 0)
    try:
        summary = summarize(entries, require_directory=require_directory)
        if len(wire.encode({'ok': True, 'entries': entries})) > wire.MAX_FRAME:
            raise ValueError('消息过大')
    except ValueError as exc:
        raise InvalidSelection('文件夹名称或目录结构超出传输限制，请调整后重新复制。') from exc
    return summary, entries, snapshots


def valid_file(item):
    return (isinstance(item, dict) and isinstance(item.get('name'), str)
            and len(item['name']) <= 255 and type(item.get('size')) is int
            and 0 <= item['size'] < MAX_FILE_SIZE)


def summarize(entries, *, require_directory=True):
    if not isinstance(entries, list) or not 1 <= len(entries) <= MAX_TREE_ENTRIES:
        raise ValueError('目录项数量无效')
    roots = []
    root_indices = []
    depths = []
    total = 0
    for index, item in enumerate(entries):
        if not valid_file(item) or type(item.get('directory')) is not bool or 'parent' not in item:
            raise ValueError('目录项信息无效')
        name, size, directory, parent = item['name'], item['size'], item['directory'], item['parent']
        if not name.encode():
            raise ValueError('目录项名称无效')
        if directory and size:
            raise ValueError('目录项大小无效')
        if parent is None:
            root, depth = len(roots), 0
            roots.append({'name': name, 'size': 0, 'directory': directory})
        elif type(parent) is int and 0 <= parent < index and entries[parent]['directory']:
            root, depth = root_indices[parent], depths[parent] + 1
        else:
            raise ValueError('目录项的父目录无效')
        if depth > MAX_TREE_DEPTH:
            raise ValueError('目录嵌套过深')
        root_indices.append(root)
        depths.append(depth)
        roots[root]['size'] += size
        total += size
    if (len(roots) > MAX_SELECTION or total >= MAX_FILE_SIZE
            or (require_directory and not any(item['directory'] for item in roots))):
        raise ValueError('目录摘要无效')
    return roots


def _fit_component(stem, suffix=''):
    # 同时限制分解后的字节长度，覆盖 macOS 与 Windows 的常见文件系统限制。
    remaining = 255 - len(unicodedata.normalize('NFD', suffix).encode())
    for index, char in enumerate(stem):
        remaining -= len(unicodedata.normalize('NFD', char).encode())
        if remaining < 0:
            stem = stem[:index]
            break
    return (stem + suffix).rstrip(' .') or '_'


def _name_key(name):
    return unicodedata.normalize('NFD', name).upper().casefold()


def _unique_name(item, index, used):
    name = _clean_name(item['name']).strip().rstrip(' .') or f'_文件{index + 1}'
    if name.partition('.')[0].rstrip().upper() in TREE_DEVICE_NAMES:
        name = '_' + name
    extension = '' if item['directory'] else Path(name).suffix
    if len(extension) > 16:
        extension = ''
    stem = name.removesuffix(extension)
    candidate = _fit_component(stem, extension)
    attempt = 0
    while _name_key(candidate) in used:
        attempt += 1
        number = str(index + 1) if attempt == 1 else f'{index + 1}-{attempt}'
        candidate = _fit_component(stem, f' ({number}){extension}')
    used.add(_name_key(candidate))
    return candidate


def output_paths(base, entries):
    paths, roots = [], []
    siblings = {}
    for index, item in enumerate(entries):
        parent = item['parent']
        if parent is None:
            path = base / str(len(roots)) / _unique_name(item, index, set())
            roots.append(str(path))
        else:
            path = paths[parent] / _unique_name(item, index, siblings.setdefault(parent, set()))
        paths.append(path)
    return paths, roots


def move_roots(roots, destination, move, check, moved):
    used = {_name_key(item.name) for item in destination.iterdir()}
    for index, source in enumerate(map(Path, roots)):
        item = {'name': source.name, 'directory': source.is_dir()}
        while True:
            check()
            target = destination / _unique_name(item, index, used)
            try:
                move(source, target)
            except FileExistsError:
                # 列出名称后，其他应用仍可能创建同名项目。
                continue
            moved.append(target)
            break


def send_bytes(sock, origin, remaining, check, advance=None):
    while remaining:
        check()
        block = origin.read(min(BLOCK, remaining))
        if not block:
            raise EOFError('源文件已变化')
        sock.sendall(block)
        remaining -= len(block)
        if advance is not None:
            advance(len(block))


def receive_bytes(sock, output, remaining, check, advance):
    with output.open('xb') as file:
        while remaining:
            check()
            block = sock.recv(min(BLOCK, remaining))
            if not block:
                raise EOFError('文件传输已中断')
            file.write(block)
            remaining -= len(block)
            advance(len(block))


def send_tree(sock, entries, snapshots, check, send_file, finish=None):
    def check_all():
        for path, expected in snapshots:
            check()
            check_source(path, expected)

    try:
        check_all()
    except (OSError, ValueError):
        wire.send(sock, {'ok': False})
        return False
    wire.send(sock, {'ok': True, 'entries': entries})
    for item, (path, expected) in zip(entries, snapshots):
        check()
        if not item['directory']:
            with open_source(path, expected) as origin:
                send_file(sock, origin, item['size'])
    # 完成帧在源文件和目录复查成功后才发送。
    check_all()
    if finish is not None:
        finish()
    wire.send(sock, {'ok': True})
    return True


def receive_tree(sock, base, check, receive_file, accept, *, require_directory=True):
    reply = wire.receive(sock)
    if reply.get('ok') is not True:
        raise InvalidSelection('源文件或目录已变化')
    entries = reply.get('entries')
    accept(summarize(entries, require_directory=require_directory))
    paths, outputs = output_paths(base, entries)
    for item, output in zip(entries, paths):
        check()
        if item['parent'] is None:
            output.parent.mkdir()
        if item['directory']:
            output.mkdir()
        else:
            receive_file(sock, output, item['size'])
    if wire.receive(sock).get('ok') is not True:
        raise ValueError('目录传输未完成')
    return outputs
