from dataclasses import replace

from clock.attacks import get_attack
from score.editions import get_edition


def _source_row(db, touch_id):
    row = db.execute(
        'SELECT source_beat, loop_round FROM attack_sources WHERE touch_id = ?', (touch_id,),
    ).fetchone()
    return (row['source_beat'], row['loop_round']) if row else (None, None)


def _original_start(db, edition_id, note_id):
    edition = get_edition(db, edition_id)
    for note in edition.notes:
        if note.note_id == note_id:
            return note.start
    raise RuntimeError('attack note is not in its frozen edition')


def resolve_origin(db, session_id, touch_id, with_loop=False):
    attack = get_attack(db, session_id, touch_id)
    if attack is None:
        raise RuntimeError('trace touch has no attack in its session')
    origin = {'edition_id': attack.edition_id, 'note_id': attack.note_id, 'attack_beat': attack.beat}
    if with_loop:
        source_beat, loop_round = _source_row(db, touch_id)
        if source_beat is None:
            source_beat = _original_start(db, attack.edition_id, attack.note_id)
        origin['source_beat'] = source_beat
        origin['loop_round'] = loop_round
    return origin


def attribute_trace(db, session_id, trace, with_loop=False):
    origins = {}

    def attribute(detail):
        touch_id = detail['touch_id']
        if touch_id not in origins:
            origins[touch_id] = resolve_origin(db, session_id, touch_id, with_loop)
        origin = origins[touch_id]
        if (detail['edition_id'], detail['note_id']) != (origin['edition_id'], origin['note_id']):
            raise RuntimeError('trace does not agree with its recorded attack')
        return {**detail, 'origin': origin}

    attributed = []
    for event in trace:
        if event.kind == 'frame':
            data = {**event.data, 'voices': [attribute(voice) for voice in event.data['voices']]}
        else:
            data = attribute(event.data)
        attributed.append(replace(event, data=data))
    return attributed
