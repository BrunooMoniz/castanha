"""Publish only the active Omarchy palette, using Castanha's existing account token."""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import tomllib
import urllib.request
from urllib.parse import urlsplit

COLOR = re.compile(r'^#[0-9a-fA-F]{6}$')


def palette(theme_dir, name, overrides=None):
    colors = tomllib.loads((theme_dir / 'colors.toml').read_text())
    shell_path = theme_dir / 'shell.toml'
    shell = tomllib.loads(shell_path.read_text()) if shell_path.exists() else {}
    fragment = theme_dir / 'shell.popups.toml'
    if fragment.exists():
        shell['popups'] = {**shell.get('popups', {}), **tomllib.loads(fragment.read_text()).get('popups', {})}
    user = tomllib.loads(overrides.read_text()) if overrides and overrides.exists() else {}
    popup = {**shell.get('popups', {}), **user.get('popups', {})}
    def pick(value, fallback):
        if value in colors:
            value = colors[value]
        if not isinstance(value, str) or not COLOR.fullmatch(value):
            value = fallback
        if not isinstance(value, str) or not COLOR.fullmatch(value):
            raise ValueError('Invalid theme color')
        return value.lower()
    bg = pick(popup.get('background'), colors.get('background', colors.get('color0')))
    fg = pick(popup.get('text'), colors.get('foreground', colors.get('color7')))
    accent = pick(colors.get('accent'), colors.get('color4', fg))
    return {'version': 1, 'name': name.strip(), 'colors': {
        'background': bg, 'foreground': fg, 'accent': accent,
        'surface': pick(colors.get('lighter_background'), bg),
        'green': pick(colors.get('green'), accent), 'red': pick(colors.get('red'), accent)}}


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise ValueError('Theme sync redirect refused')


def publish(*, force=False):
    from castanha.config import load_config, get_state_dir
    from castanha.secure_io import read_json_bounded
    cfg = load_config()['zinom']
    if not cfg.get('enabled') or not cfg.get('token', '').startswith('acct_'):
        raise ValueError('Castanha requires an account connection')
    endpoint = urlsplit(cfg.get('endpoint', ''))
    if endpoint.scheme != 'https' or endpoint.hostname not in ('zinom.ai', 'app.zinom.ai'):
        raise ValueError('Unsupported Zinom endpoint')
    state = get_state_dir()
    state.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (state / 'theme-sync.lock').open('w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        current = Path(os.environ.get('XDG_STATE_HOME', str(Path.home() / '.local/state'))) / 'omarchy/current'
        name = (current / 'theme.name').read_text().strip()
        theme = palette(current / 'theme', name, Path.home() / '.config/omarchy/shell.toml')
        if (current / 'theme.name').read_text().strip() != name:
            raise ValueError('Theme changed while reading; retry later')
        payload = json.dumps(theme, sort_keys=True).encode()
        # Account changes must republish, even when the palette did not change.
        key = hashlib.sha256(payload + cfg['token'].encode()).hexdigest()
        receipt = state / 'theme-sync-receipt.json'
        try:
            previous = json.loads(receipt.read_text())
        except (OSError, ValueError):
            previous = {}
        if previous.get('key') == key and not force:
            return
        request = urllib.request.Request('https://app.zinom.ai/portal/castanha/theme/publish',
            data=payload, headers={'Authorization': 'Bearer ' + cfg['token'], 'Content-Type': 'application/json',
                'User-Agent': 'Castanha/0.4', 'Origin': 'https://app.zinom.ai'}, method='POST')
        with urllib.request.build_opener(NoRedirect).open(request, timeout=20) as response:
            reply = read_json_bounded(response, 16384)
        received = reply.get('theme', {})
        if response.status != 200 or received.get('colors') != theme['colors'] or received.get('name') != name:
            raise ValueError('Theme receipt mismatch')
        from castanha.durability import write_json
        write_json(receipt, {'key': key, 'name': name, 'revision': received['revision']})
        print('Castanha theme synchronized: ' + name)


if __name__ == '__main__':
    try:
        publish()
    except Exception as error:
        # Never print config, headers, request URLs or server response bodies.
        print('Castanha theme sync pending: ' + type(error).__name__, file=sys.stderr)
        sys.exit(1)
