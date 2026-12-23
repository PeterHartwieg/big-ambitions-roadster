#!/usr/bin/env python3
"""Judge a Player.log against the "Log lines" list in CHECKS.md.

Usage: check-log.py Player.log [--version X.Y.Z] [--only CHECK]... [--json]

Reads the lines the mod logs and reports PASS, FAIL or NOT SEEN for each check. The
version defaults to the one in ModManifest.asset; a log with several mod loads is split
at each `Version ... loading.` line and only loads of that version are judged. With
--only, the startup and lines checks still run. A roll with a contact between its start
and landing proves nothing about the thrusters, so it is listed but neither passes nor
fails. Corner lines between a roll's start and its landing are not judged. Exit code: 0 all passed, 1 a check failed, 2 bad usage, 3 nothing failed but a
check was not seen. The checks cover the log only, not how the car looks or feels.
"""
import argparse
import hashlib
import json
import re
import statistics
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
MANIFEST = REPO / 'unity/Roadster/ModManifest.asset'

LAUNCH_SECONDS = {'motors': (1.25, 1.35), 'nitrogen': (0.57, 0.63)}
LAUNCH_LIMIT = 1.5
HOLD_THROTTLE = 0.7
PLUMES = (4, 2)
ROLL_MIN_MPH = 4
ROLL_PEAK = (5.8, 6.8)
ROLL_DEGREES = 360
ROLL_AIR_SECONDS = (2.4, 2.8)
MAX_TOUCHDOWN = 5
TILT_LIMIT = 10
LOAD_LIMIT = 14000
COMPRESSION_LIMIT = 70
WHEELS = 4

CHECKS = ('startup', 'lines', 'plumes', 'motors', 'nitrogen', 'roll-right', 'roll-left', 'corners')
ALWAYS = ('startup', 'lines')
PASS, FAIL, NOT_SEEN = 'PASS', 'FAIL', 'NOT SEEN'

NUM = r'(-?\d+(?:[.,]\d+)?)'
SOURCE = re.compile(r'\[(?:Mod:)?Roadster\] ?(.*)')
WHEEL = re.compile(rf'([^;]+?) (down|UP) load {NUM} N compressed {NUM}% slip {NUM}/{NUM} on ')
EVENTS = {kind: re.compile(pattern) for kind, pattern in {
    'version': r'Version (\S+) loading\.',
    'registered': r'Vehicle registered: roadster:vehicletype_roadster \(price .+\)\.',
    'harmony': r'Harmony .+\.',
    'active': r'Active: (.+)\.',
    'plumes': r'Plumes found: (\d+) rear, (\d+) down\.',
    'setup': r'Setup: mass .+',
    'mode': r'Launch mode: (motors|nitrogen)\.',
    'launch-started': rf'Launch started \((motors|nitrogen), target 0-60 mph in {NUM} s\)\.',
    'launch': rf'Launch \((motors|nitrogen)\): 0-60 mph in {NUM} s \(target {NUM} s\)\.',
    'launch-ended': rf'Launch ended at {NUM} mph after {NUM} s \(throttle {NUM}, steering {NUM}, wheels down (\d+)\)\.',
    'roll': rf'Barrel roll to the (left|right) at {NUM} mph\.',
    'landed': rf'Barrel roll landed: peak {NUM} m, rolled {NUM} degrees, touchdown {NUM} m/s, '
              rf'{NUM} degrees off level, {NUM} s in the air\.',
    'corner': rf'Corner: {NUM} mph, steer {NUM}, lateral {NUM} g, throttle {NUM}, brakes {NUM}; (.+)\.',
    'contact': r'Contact \((?:hit|touching)\) with the car\'s .+',
}.items()}
DEALER = 'VehicleContractSettings.SetListOfVehiclesForSale'


def number(text):
    return float(text.replace(',', '.'))


def classify(message):
    for kind, pattern in EVENTS.items():
        match = pattern.fullmatch(message)
        if match and (kind != 'corner' or len(WHEEL.findall(match.group(6))) == WHEELS):
            return kind, match.groups()
    return 'unexpected', (message,)


def read_events(text):
    events = []
    for line, raw in enumerate(text.split('\n'), 1):
        match = SOURCE.search(raw.rstrip('\r'))
        if match:
            kind, values = classify(match.group(1).rstrip())
            events.append((line, kind, values))
    return events


def split_loads(events):
    loads = []
    for event in events:
        if event[1] == 'version' or not loads:
            loads.append([])
        loads[-1].append(event)
    return loads


def load_version(load):
    return load[0][2][0] if load[0][1] == 'version' else None


def pick(load, kind):
    return [(line, values) for line, found, values in load if found == kind]


def result(problems, detail, seen=True):
    if problems:
        return {'status': FAIL, 'detail': '; '.join(problems)}
    return {'status': PASS if seen else NOT_SEEN, 'detail': detail}


def check_startup(loads, version, found):
    if not loads:
        return result([f'no load of version {version} (found: {", ".join(found) or "none"})'], '')
    problems = []
    for load in loads:
        line = load[0][0]
        if not pick(load, 'registered'):
            problems.append(f'line {line}: vehicle not registered')
        if DEALER not in [values[0] for _, values in pick(load, 'active')]:
            problems.append(f'line {line}: dealer patch not active')
    return result(problems, f'version {version}, vehicle registered, dealer patch active ({len(loads)} load(s))')


def check_lines(loads, strays):
    bad = [(line, values[0]) for load in loads for line, values in pick(load, 'unexpected')]
    problems = [f'line {line}: unexpected or error line: {text[:160]}' for line, text in bad]
    problems += [f'line {line}: roll landing without a start' for line in strays]
    return result(problems, 'no error or unknown Roadster lines', bool(loads))


def check_plumes(loads):
    found = [(line, tuple(map(int, values))) for load in loads for line, values in pick(load, 'plumes')]
    problems = [f'line {line}: {rear} rear, {down} down' for line, (rear, down) in found if (rear, down) != PLUMES]
    return result(problems, f'{PLUMES[0]} rear, {PLUMES[1]} down' if found else 'no plume line', bool(found))


def check_launch(loads, mode):
    low, high = LAUNCH_SECONDS[mode]
    runs = [(line, number(values[1])) for load in loads for line, values in pick(load, 'launch') if values[0] == mode]
    problems = [f'line {line}: {seconds:.2f} s, not {low:.2f} to {high:.2f}' for line, seconds in runs
                if not low <= seconds <= high]
    if not runs:
        return result([], 'no completed 0-60 run', False)
    times = [seconds for _, seconds in runs]
    return result(problems, f'{len(runs)} run(s), median {statistics.median(times):.2f} s, '
                            f'{min(times):.2f} to {max(times):.2f}')


def find_rolls(loads):
    rolls, strays = [], []
    for load in loads:
        current = None
        for line, kind, values in load:
            if kind == 'roll':
                current = {'line': line, 'direction': values[0], 'mph': number(values[1]), 'contacts': [], 'corners': [],
                           'landing': None}
                rolls.append(current)
            elif kind == 'contact' and current:
                current['contacts'].append(line)
            elif kind == 'corner' and current:
                current['corners'].append(line)
            elif kind == 'landed':
                if current:
                    current['landing'] = tuple(map(number, values))
                else:
                    strays.append(line)
                current = None
    return rolls, strays


def roll_problems(roll):
    problems = []
    if roll['mph'] < ROLL_MIN_MPH:
        problems.append(f'started at {roll["mph"]:.0f} mph')
    if roll['landing'] is None:
        return problems if roll['contacts'] else problems + ['no landing line']
    if roll['contacts']:
        return problems
    peak, rolled, touchdown, tilt, air = roll['landing']
    if not ROLL_PEAK[0] <= peak <= ROLL_PEAK[1]:
        problems.append(f'peak {peak:.1f} m')
    if rolled != ROLL_DEGREES:
        problems.append(f'rolled {rolled:.0f} degrees')
    if touchdown > MAX_TOUCHDOWN:
        problems.append(f'touchdown {touchdown:.1f} m/s')
    if tilt >= TILT_LIMIT:
        problems.append(f'{tilt:.0f} degrees off level')
    if not ROLL_AIR_SECONDS[0] <= air <= ROLL_AIR_SECONDS[1]:
        problems.append(f'{air:.2f} s in the air')
    return problems


def check_rolls(rolls, direction):
    rolls = [roll for roll in rolls if roll['direction'] == direction]
    problems = [f'line {roll["line"]}: {", ".join(found)}' for roll in rolls if (found := roll_problems(roll))]
    clean = [roll for roll in rolls if not roll['contacts']]
    touched = [str(roll['line']) for roll in rolls if roll['contacts']]
    detail = f'{len(clean)} clean roll(s)'
    if touched:
        detail += f'; not counted, the car touched something: line {", ".join(touched)}'
    return result(problems, detail, bool(clean))


def check_corners(loads):
    problems, skipped, count, top_load, top_compression = [], 0, 0, 0, 0
    for load in loads:
        in_air = {line for roll in find_rolls([load])[0] if roll['landing'] for line in roll['corners']}
        skipped += len(in_air)
        for line, values in pick(load, 'corner'):
            if line in in_air:
                continue
            count += 1
            for name, contact, force, compression, *_ in WHEEL.findall(values[5]):
                name, force, compression = name.strip(), number(force), number(compression)
                top_load, top_compression = max(top_load, force), max(top_compression, compression)
                if contact == 'UP':
                    problems.append(f'line {line}: {name} UP')
                if force >= LOAD_LIMIT:
                    problems.append(f'line {line}: {name} load {force:.0f} N')
                if compression >= COMPRESSION_LIMIT:
                    problems.append(f'line {line}: {name} compressed {compression:.0f}%')
    detail = f'{count} line(s), top load {top_load:.0f} N, top compression {top_compression:.0f}%' if count else 'no corner line'
    if skipped:
        detail += f'; not counted, logged during a roll: {skipped}'
    return result(problems, detail, bool(count))


def launch_notes(loads):
    timed_out = [str(line) for load in loads for line, values in pick(load, 'launch-ended')
                 if number(values[1]) > LAUNCH_LIMIT and number(values[2]) >= HOLD_THROTTLE]
    if not timed_out:
        return []
    return [f'{len(timed_out)} launch(es) hit the {LAUNCH_LIMIT} s limit below 60 mph with the throttle held: '
            f'line {", ".join(timed_out)}']


def judge(text, version, only=()):
    every = split_loads(read_events(text))
    loads = [load for load in every if load_version(load) == version]
    others = [load_version(load) or 'unknown' for load in every if load_version(load) != version]
    rolls, strays = find_rolls(loads)
    checks = {
        'startup': check_startup(loads, version, others),
        'lines': check_lines(loads, strays),
        'plumes': check_plumes(loads),
        'motors': check_launch(loads, 'motors'),
        'nitrogen': check_launch(loads, 'nitrogen'),
        'roll-right': check_rolls(rolls, 'right'),
        'roll-left': check_rolls(rolls, 'left'),
        'corners': check_corners(loads),
    }
    if only:
        checks = {name: check for name, check in checks.items() if name in only or name in ALWAYS}
    notes = launch_notes(loads)
    if others:
        notes.append(f'not judged, other versions: {", ".join(others)}')
    statuses = {check['status'] for check in checks.values()}
    verdict = FAIL if FAIL in statuses else NOT_SEEN if NOT_SEEN in statuses else PASS
    return {'version': version, 'verdict': verdict, 'checks': checks, 'notes': notes}


def manifest_version():
    return re.search(r'^  Version: (\S+)$', MANIFEST.read_text(encoding='utf-8'), re.M).group(1)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('log', type=Path)
    parser.add_argument('--version', help='mod version to judge (default: ModManifest.asset)')
    parser.add_argument('--only', action='append', choices=CHECKS, default=[], help='limit the checks; repeatable')
    parser.add_argument('--json', action='store_true', help='print the report as JSON, with the log SHA-256')
    args = parser.parse_args(argv)
    try:
        data = args.log.read_bytes()
    except OSError as error:
        parser.error(f'cannot read {args.log}: {error.strerror}')
    report = judge(data.decode('utf-8-sig', errors='replace'), args.version or manifest_version(), args.only)
    if args.json:
        print(json.dumps({'log': args.log.name, 'log_sha256': hashlib.sha256(data).hexdigest(), **report}, indent=2))
    else:
        for name, check in report['checks'].items():
            print(f'{check["status"]:<8}  {name:<10}  {check["detail"]}')
        for note in report['notes']:
            print(f'Note: {note}')
        print(f'{report["verdict"]}: {args.log.name}, Roadster {report["version"]}')
    return {PASS: 0, FAIL: 1, NOT_SEEN: 3}[report['verdict']]


if __name__ == '__main__':
    sys.exit(main())
