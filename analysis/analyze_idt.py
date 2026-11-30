"""Offline exploratory I-DT for WebGazer JSON v1/v2/v3. Python 3.8+, stdlib only.
Does not modify source JSON, Django, or any browser scripts.
"""
import argparse
import csv
import json
import math
from pathlib import Path
from statistics import mean


def finite(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def inside(x, y, rect):
    return (isinstance(rect, dict) and
            all(finite(rect.get(k)) for k in ('left', 'top', 'right', 'bottom')) and
            rect['left'] <= x <= rect['right'] and rect['top'] <= y <= rect['bottom'])


def dispersion(points):
    xs = [p['x'] for p in points]
    ys = [p['y'] for p in points]
    return max(xs) - min(xs) + max(ys) - min(ys)


def segments(record, gap):
    """Break at invalid/offscreen samples, non-increasing time, or long gaps."""
    onset, click = record['error_onset_ms'], record['click_ms']
    viewport = record['viewport']
    segment = []
    for s in record['samples']:
        t, x, y = s.get('browser_time_ms'), s.get('x'), s.get('y')
        if finite(t) and not onset <= t <= click:
            continue
        valid = (s.get('valid') is True and all(finite(v) for v in (t, x, y))
                 and 0 <= x < viewport['width'] and 0 <= y < viewport['height'])
        if not valid:
            if segment:
                yield segment
            segment = []
            continue
        if segment and not 0 < t - segment[-1]['browser_time_ms'] <= gap:
            yield segment
            segment = []
        segment.append(s)
    if segment:
        yield segment


def detect(points, minimum, threshold):
    """Grow a minimum-duration window while (maxX-minX)+(maxY-minY) <= D."""
    i = 0
    while i < len(points):
        j = i + 1
        while j < len(points) and points[j]['browser_time_ms'] - points[i]['browser_time_ms'] < minimum:
            j += 1
        if j == len(points):
            break
        j += 1  # exclusive end
        if dispersion(points[i:j]) > threshold:
            i += 1
            continue
        while j < len(points) and dispersion(points[i:j+1]) <= threshold:
            j += 1
        yield points[i:j]
        i = j


def analyze(record, minimum, threshold, gap):
    onset = record['error_onset_ms']
    groups = list(segments(record, gap))
    valid = [p for group in groups for p in group]
    first = next((p['browser_time_ms'] - onset for p in valid
                  if inside(p['x'], p['y'], p.get('target_aoi'))), None)
    fixations = []
    for group in groups:
        for f in detect(group, minimum, threshold):
            start, end = f[0]['browser_time_ms'], f[-1]['browser_time_ms']
            x, y = mean(p['x'] for p in f), mean(p['y'] for p in f)
            # Match centroid to the actual AOI at the nearest sample to temporal midpoint.
            mid = min(f, key=lambda p: abs(p['browser_time_ms'] - (start+end)/2))
            rect = mid.get('target_aoi')
            known = isinstance(rect, dict) and all(finite(rect.get(k)) for k in ('left','top','right','bottom'))
            fixations.append(dict(start_ms=round(start-onset, 3), end_ms=round(end-onset, 3),
                                  duration_ms=round(end-start, 3), centroid_x=round(x, 3),
                                  centroid_y=round(y, 3), dispersion_px=round(dispersion(f), 3),
                                  sample_count=len(f), in_target_aoi=inside(x,y,rect) if known else None))
    hits = [f for f in fixations if f['in_target_aoi'] is True]
    unknown = sum(f['in_target_aoi'] is None for f in fixations)
    row = {k: record.get(k) for k in ('trial_number','condition','target_position','target_field',
            'clicked_correct_field','response_time_ms','server_saved')}
    row.update(legacy_aoi_ms=record.get('time_to_target_aoi_ms'),
               first_entry_ms=None if first is None else round(first,3),
               ttff_idt_ms=hits[0]['start_ms'] if hits and not unknown else None,
               idt_fixation_count=len(fixations),
               idt_target_fixation_count=len(hits) if not unknown and valid else None,
               idt_target_duration_ms=round(sum(f['duration_ms'] for f in hits),3) if not unknown and valid else None,
               total_samples=len(record['samples']), usable_samples=len(valid),
               unknown_fixation_aoi_count=unknown, quality_flags=';'.join(record.get('quality_flags',[])))
    return row, fixations


def write_csv(path, rows, fields):
    with path.open('w', encoding='utf-8-sig', newline='') as file:
        writer = csv.DictWriter(file, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def self_test():
    rect = dict(left=0, top=0, right=100, bottom=100)
    def point(t, x=50, y=50, valid=True):
        return dict(browser_time_ms=t, x=x, y=y, valid=valid, target_aoi=rect)
    def trial(samples):
        return dict(error_onset_ms=0, click_ms=1000, viewport=dict(width=1000,height=1000), samples=samples)
    p = [point(t) for t in range(0, 251, 25)]
    r, f = analyze(trial(p), 100, 60, 75)
    assert r['ttff_idt_ms'] == 0 and len(f) == 1 and f[0]['duration_ms'] == 250
    p = [point(t, x=50 if t < 150 else 500) for t in range(0, 301, 25)]
    r, f = analyze(trial(p), 100, 60, 75)
    assert len(f) == 2 and r['idt_target_fixation_count'] == 1
    p = [point(0),point(25),point(50),point(150),point(175),point(200)]
    assert analyze(trial(p),100,60,75)[0]['ttff_idt_ms'] is None
    p = [point(0),point(25),point(50,valid=False),point(75),point(100),point(125)]
    assert analyze(trial(p),100,60,75)[0]['ttff_idt_ms'] is None
    # All points within wide AOI but moving too far to be one fixation.
    p = [point(t, x=10+t/2) for t in range(0,151,25)]
    assert analyze(trial(p),100,40,75)[0]['ttff_idt_ms'] is None
    # Brief excursions outside AOI, yet stable centroid inside.
    p = [point(t,y=95 if i%2==0 else 105) for i,t in enumerate(range(0,151,25))]
    assert analyze(trial(p),100,60,75)[0]['ttff_idt_ms'] == 0
    print('Self-test passed (6 checks).')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('json_file', nargs='?', type=Path)
    parser.add_argument('--min-ms', type=float, default=100)
    parser.add_argument('--dispersion-px', type=float, default=60)
    parser.add_argument('--max-gap-ms', type=float, default=75)
    parser.add_argument('--self-test', action='store_true')
    args = parser.parse_args()
    if args.self_test:
        self_test()
        if args.json_file is None:
            return
    if not args.json_file or not all(finite(v) and v>0 for v in (args.min_ms,args.dispersion_px,args.max_gap_ms)):
        parser.error('Supply a JSON path and positive finite thresholds.')
    path = args.json_file.resolve()
    data = json.loads(path.read_text(encoding='utf-8-sig'))
    if data.get('schema_version') not in ('webgazer-validation-v1','webgazer-validation-v2','webgazer-validation-v3') or data.get('coordinate_space') != 'viewport_css_px':
        parser.error('Unsupported JSON: expected WebGazer v1/v2/v3 in viewport CSS pixels.')
    records = data.get('records',[])
    if not records:
        parser.error('No trials: choose the final JSON downloaded after the experiment.')
    rows, fixation_rows = [], []
    for record in records:
        row, fs = analyze(record,args.min_ms,args.dispersion_px,args.max_gap_ms)
        row = dict(participant_id=data.get('participant_id'),run_id=data.get('run_id'),**row)
        rows.append(row)
        for i,f in enumerate(fs,1):
            fixation_rows.append(dict(participant_id=row['participant_id'],run_id=row['run_id'],trial_number=row['trial_number'],fixation_number=i,**f))
    folder = path.parent / (path.stem + '_idt')
    suffix = 1
    while folder.exists():
        folder = path.parent / (path.stem + '_idt_' + str(suffix))
        suffix += 1
    folder.mkdir()
    write_csv(folder/'trials_idt.csv',rows,list(rows[0]))
    write_csv(folder/'fixations_idt.csv',fixation_rows,['participant_id','run_id','trial_number','fixation_number','start_ms','end_ms','duration_ms','centroid_x','centroid_y','dispersion_px','sample_count','in_target_aoi'])
    settings = dict(source=path.name,source_status=data.get('status'),post_validation_status=data.get('post_validation_status'),
                    quality_flags=data.get('quality_flags'),min_ms=args.min_ms,dispersion_px=args.dispersion_px,max_gap_ms=args.max_gap_ms,
                    dispersion='range_x + range_y (CSS px)',aoi_rule='centroid in strict target AOI at nearest sample to temporal midpoint',
                    time_reference='browser callback; from error onset; duration=last-first',exploratory=True)
    (folder/'settings.json').write_text(json.dumps(settings,indent=2),encoding='utf-8')
    print('Participant:',data.get('participant_id'),'| Trials:',len(rows),'| Source status:',data.get('status'))
    print('I-DT:',args.min_ms,'ms; dispersion <=',args.dispersion_px,'CSS px; gap <=',args.max_gap_ms,'ms')
    print('Quality flags:',data.get('quality_flags'))
    for label, subset in [('ALL',rows),('CORRECT',[r for r in rows if r['clicked_correct_field'] is True])]+[(c+' '+p,[r for r in rows if r['condition']==c and r['target_position']==p]) for c in ('local','global') for p in ('top','bottom')]:
        if subset:
            counts = [sum(r[k] is not None for r in subset) for k in ('legacy_aoi_ms','first_entry_ms','ttff_idt_ms')]
            print(f'{label:14s} n={len(subset):2d} | legacy={counts[0]:2d} | first entry={counts[1]:2d} | I-DT TTFF={counts[2]:2d}')
    print('Fixations:',len(fixation_rows),'| Results:',folder)
    if data.get('status') not in ('completed','trials_completed'):
        print('WARNING: unfinished source file.')


if __name__ == '__main__':
    main()
