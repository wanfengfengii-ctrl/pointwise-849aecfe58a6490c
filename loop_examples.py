import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from demo import local_server, sample


def beat(client, session, index):
    return client.post('/beat', session_id=session, beat=index)


def open_score(client, score):
    edition = client.post('/freeze', **score)['edition_id']
    session = client.post('/open', edition_id=edition)['session_id']
    return edition, session


def ordinary(client, score, try_loop=False):
    edition, session = open_score(client, score)
    first = beat(client, session, 1)
    assert [(a['note_id'], a['channel']) for a in first['attacks']] == [('A', 1), ('P', 2)]
    if try_loop:
        status, _ = client.call('/loop', body={'session_id': session, 'end_beat': 4, 'rounds': 2})
        assert status == 409
    outputs = [first] + [beat(client, session, index) for index in range(2, 7)]
    actual = [(a['note_id'], a['beat']) for output in outputs for a in output['attacks']]
    assert actual == [(n['note_id'], n['start']) for n in score['notes']]
    assert all(output['frame']['edition_id'] == edition for output in outputs)
    receipt = client.post('/close', session_id=session)
    report = client.get('/report', report_id=receipt['report_id'])
    assert [e['data']['note_id'] for e in report['events'] if e['kind'] == 'attack'] == [name for name, _ in actual]
    return {'title': score['title'], 'attacks': actual, 'report_id': receipt['report_id']}


def run_path(path, score, rounds, retained_rounds, shared_note, release_first=False):
    resume = 2 + 2 * retained_rounds
    with local_server(path) as client:
        edition, session = open_score(client, score)
        first = beat(client, session, 1)
        held = next(a for a in first['attacks'] if a['note_id'] == 'P')
        request = client.post('/loop', session_id=session, end_beat=4, rounds=rounds)
        assert request['first_beat'] == 2
        loop = request['loop_id']
        outputs = {index: beat(client, session, index) for index in (2, 3)}

    shared = next(a for a in outputs[3]['attacks'] if a['note_id'] == shared_note)
    assert shared['channel'] == held['channel']
    released = None
    with local_server(path) as client:
        status, _ = client.call('/change', body={'session_id': session, 'edition_id': edition, 'beat': 4})
        assert status == 409
        for index in range(3, resume + 3):
            if index > 3:
                outputs[index] = beat(client, session, index)
            if index == resume - 1 and retained_rounds < rounds:
                stopped = client.post('/stop_loop', session_id=session, loop_id=loop)
                assert stopped['resume_beat'] == resume
            if index == 5 and release_first:
                second = next(a for a in outputs[index]['attacks'] if a['note_id'] == shared_note)
                sounding = {v['touch_id']: v for v in outputs[index]['frame']['voices']}
                assert second['touch_id'] != shared['touch_id']
                assert sounding[second['touch_id']]['bend_cents'] == sounding[shared['touch_id']]['bend_cents'] == 20
                released = client.post('/release', session_id=session, touch_id=shared['touch_id'])
                assert released['touch_id'] == shared['touch_id']
        receipt = client.post('/close', session_id=session)
        report = client.get('/report', report_id=receipt['report_id'])

    for index in range(2, resume):
        progress = outputs[index]['loop']
        assert (progress['loop_id'], progress['round']) == (loop, 1 + (index - 2) // 2)
    progress = outputs[resume]['loop']
    assert progress['loop_id'] == loop and progress['resumed'] is True
    tail = [(index, a['note_id']) for index, output in outputs.items() for a in output['attacks'] if a['note_id'] == 'T']
    assert tail == [(resume, 'T')]
    assert (report['loop']['loop_id'], report['loop']['resume_beat']) == (loop, resume)
    attacks = [e['data'] for e in report['events'] if e['kind'] == 'attack' and e['data']['note_id'] == shared_note]
    assert len({a['touch_id'] for a in attacks}) == len(attacks) == retained_rounds
    for index, attack in enumerate(attacks):
        origin = attack['origin']
        assert (origin['edition_id'], origin['source_beat'], origin['loop_round']) == (edition, 3, index + 1)
        assert attack['beat'] == 3 + 2 * index
    if released is not None:
        live = {v['touch_id'] for v in outputs[6]['frame']['voices']}
        assert attacks[1]['touch_id'] in live and attacks[0]['touch_id'] not in live
        assert any(e['kind'] == 'release' and e['data']['sequence'] == released['sequence'] for e in report['events'])
    with local_server(path) as client:
        assert client.get('/report', report_id=receipt['report_id']) == report
    return {'rounds': retained_rounds, 'resume_beat': resume, 'shared_attacks': attacks, 'report_id': receipt['report_id']}


def main():
    parser = argparse.ArgumentParser(description='Replay the classroom loop examples over HTTP')
    parser.add_argument('--original', action='store_true', help='check ordinary V1 playback of the example scores')
    args = parser.parse_args()
    cases = sample('loops.json')
    with TemporaryDirectory(prefix='rehearsal-loop-') as folder:
        path = Path(folder) / 'rehearsal.sqlite3'
        if args.original:
            with local_server(path) as client:
                results = [ordinary(client, score) for score in cases.values()]
        else:
            results = [run_path(path, cases['shared_exit'], 2, 1, 'Q'),
                       run_path(path, cases['shared_exit'], 2, 2, 'Q', release_first=True),
                       run_path(path, cases['shared_continue'], 2, 1, 'R'),
                       run_path(path, cases['shared_continue'], 2, 2, 'R'),
                       run_path(path, cases['shared_exit'], 3, 2, 'Q')]
            with local_server(path) as client:
                results.append(ordinary(client, cases['no_room'], try_loop=True))
        print(json.dumps(results, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
