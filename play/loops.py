import json
from dataclasses import dataclass

from clock.beats import beat_position
from desk.sessions import require_open_session
from desk.storage import BusinessError
from play.allocation import color_groups
from play.overlap import curves_conflict
from play.state import PlaybackState, save_playback_state
from play.voices import active_voices
from score.editions import get_edition
from score.notes import ScoreNote


@dataclass(frozen=True)
class LoopPlan:
    round_channels: tuple[tuple[int, ...], ...]
    tail_channels: dict[int, tuple[int, ...]]

    def to_record(self):
        return {
            'round_channels': [list(row) for row in self.round_channels],
            'tail_channels': {str(k): list(row) for k, row in self.tail_channels.items()},
        }

    @classmethod
    def from_record(cls, record):
        return cls(
            tuple(tuple(row) for row in record['round_channels']),
            {int(k): tuple(row) for k, row in record['tail_channels'].items()},
        )


@dataclass(frozen=True)
class Loop:
    loop_id: int
    session_id: int
    edition_id: int
    start_beat: int
    end_beat: int
    rounds: int
    state: str
    cancelled_round: int | None
    resume_beat: int | None
    plan: LoopPlan

    @property
    def length(self):
        return self.end_beat - self.start_beat

    @property
    def played_rounds(self):
        return self.rounds if self.cancelled_round is None else self.cancelled_round

    @property
    def tail_start(self):
        return self.start_beat + self.played_rounds * self.length


def _row(row):
    return Loop(row['loop_id'], row['session_id'], row['edition_id'], row['start_beat'], row['end_beat'],
                row['rounds'], row['state'], row['cancelled_round'], row['resume_beat'],
                LoopPlan.from_record(json.loads(row['plan'])))


def get_loop(db, session_id) -> Loop | None:
    row = db.execute('SELECT * FROM loops WHERE session_id = ?', (session_id,)).fetchone()
    return _row(row) if row else None


def get_loop_by_id(db, loop_id) -> Loop:
    row = db.execute('SELECT * FROM loops WHERE loop_id = ?', (loop_id,)).fetchone()
    if row is None:
        raise BusinessError(404, 'loop_not_found', 'loop request was not found')
    return _row(row)


def active_loop(db, session_id) -> Loop | None:
    loop = get_loop(db, session_id)
    return loop if loop is not None and loop.state == 'active' else None


def _shifted(note: ScoreNote, attack_beat: int) -> ScoreNote:
    return ScoreNote(note.note_id, attack_beat, attack_beat + (note.end - note.start), note.bends)


def _instances(segment, tail, start, length, rounds):
    round_notes, tail_notes = {}, {}
    for round_index in range(1, rounds + 1):
        for index, note in enumerate(segment):
            attack = start + (round_index - 1) * length + (note.start - start)
            round_notes[('r', round_index, index)] = _shifted(note, attack)
    for played in range(1, rounds + 1):
        for index, note in enumerate(tail):
            attack = start + played * length + (note.start - (start + length))
            tail_notes[('t', played, index)] = _shifted(note, attack)
    return round_notes, tail_notes


def plan_loop(edition, start, end, rounds, sounding) -> LoopPlan | None:
    """Find channels that realize every selectable continuation of the loop.

    A note attacked in round ``r`` is committed before the teacher decides, so it
    must coexist with every still-selectable future (rounds ``r..rounds`` and each
    possible tail placement). Tail placements are modelled as separate variables
    per retained round count; they never constrain rounds that would already have
    been skipped.
    """
    segment = [note for note in edition.notes if start <= note.start < end]
    tail = [note for note in edition.notes if note.start >= end]
    length = end - start
    round_notes, tail_notes = _instances(segment, tail, start, length, rounds)

    keys = list(round_notes) + list(tail_notes)
    fixed = {}
    for key, note in {**round_notes, **tail_notes}.items():
        forbidden = set()
        for voice in sounding:
            if curves_conflict(note, voice.note):
                forbidden.add(voice.channel)
        if len(forbidden) > 1:
            return None
        if forbidden:
            fixed[key] = 2 if 1 in forbidden else 1

    edges = []
    round_keys = list(round_notes)
    tail_keys = list(tail_notes)
    for left in range(len(round_keys)):
        for right in range(left + 1, len(round_keys)):
            if curves_conflict(round_notes[round_keys[left]], round_notes[round_keys[right]]):
                edges.append((round_keys[left], round_keys[right]))
    for tail_key in tail_keys:
        played = tail_key[1]
        for other in tail_keys:
            if other[1] == played and other[0] > tail_key[0]:
                if curves_conflict(tail_notes[tail_key], tail_notes[other]):
                    edges.append((tail_key, other))
        for round_key in round_keys:
            if round_key[1] <= played and curves_conflict(tail_notes[tail_key], round_notes[round_key]):
                edges.append((round_key, tail_key))

    colors = color_groups(keys, edges, fixed)
    if colors is None:
        return None

    round_channels = tuple(
        tuple(colors[('r', round_index, index)] for index in range(len(segment)))
        for round_index in range(1, rounds + 1)
    )
    tail_channels = {
        played: tuple(colors[('t', played, index)] for index in range(len(tail)))
        for played in range(1, rounds + 1)
    }
    return LoopPlan(round_channels, tail_channels)


def request_loop(db, session_id, end_beat, rounds):
    require_open_session(db, session_id)
    if rounds not in (2, 3):
        raise BusinessError(400, 'invalid_request', 'rounds must be 2 or 3')
    if get_loop(db, session_id) is not None:
        raise BusinessError(409, 'loop_already_used', 'this session already has a loop')
    pending = db.execute(
        "SELECT 1 FROM changeovers WHERE session_id = ? AND outcome = 'pending' LIMIT 1", (session_id,),
    ).fetchone()
    if pending is not None:
        raise BusinessError(409, 'change_pending', 'a change request is still pending')

    last_beat = beat_position(db, session_id).last_beat
    start = last_beat + 1
    if end_beat <= start:
        raise BusinessError(400, 'invalid_request', 'end_beat must be after the loop start beat')
    edition_id = db.execute('SELECT edition_id FROM playback WHERE session_id = ?', (session_id,)).fetchone()['edition_id']
    edition = get_edition(db, edition_id)
    plan = plan_loop(edition, start, end_beat, rounds, active_voices(db, session_id))
    if plan is None:
        raise BusinessError(409, 'no_channel_assignment', 'loop rounds cannot be assigned on two channels')

    row = db.execute(
        '''INSERT INTO loops (session_id, edition_id, start_beat, end_beat, rounds, plan)
           VALUES (?, ?, ?, ?, ?, ?)''',
        (session_id, edition_id, start, end_beat, rounds, json.dumps(plan.to_record())),
    )
    save_playback_state(db, session_id, PlaybackState(edition_id, ()))
    return {'loop_id': row.lastrowid, 'first_beat': start}


def stop_loop(db, session_id, loop_id):
    require_open_session(db, session_id)
    loop = get_loop_by_id(db, loop_id)
    if loop.session_id != session_id:
        raise BusinessError(404, 'loop_not_found', 'loop request was not found')
    if loop.state != 'active':
        raise BusinessError(409, 'loop_resumed', 'the loop has already resumed')
    if loop.cancelled_round is not None:
        raise BusinessError(409, 'loop_already_cancelled', 'later rounds were already cancelled')

    last_beat = beat_position(db, session_id).last_beat
    if last_beat < loop.start_beat:
        raise BusinessError(409, 'loop_not_started', 'at least one beat of the first round must play first')
    round_index = 1 + (last_beat - loop.start_beat) // loop.length
    if round_index >= loop.rounds:
        raise BusinessError(409, 'loop_final_round', 'the final round cannot be cancelled')
    resume = loop.start_beat + round_index * loop.length
    db.execute(
        'UPDATE loops SET cancelled_round = ?, resume_beat = ? WHERE loop_id = ?',
        (round_index, resume, loop.loop_id),
    )
    return {'loop_id': loop.loop_id, 'resume_beat': resume}


def mark_resumed(db, loop, beat):
    db.execute(
        "UPDATE loops SET state = 'resumed', resume_beat = ? WHERE loop_id = ? AND state = 'active'",
        (beat, loop.loop_id),
    )


def round_instance(loop: Loop, note: ScoreNote, round_index: int) -> ScoreNote:
    attack = loop.start_beat + (round_index - 1) * loop.length + (note.start - loop.start_beat)
    return _shifted(note, attack)


def tail_schedule(loop: Loop, tail_notes):
    """Shifted tail notes for the retained round count, with channels and source beats."""
    offset = loop.tail_start - loop.end_beat
    channels = loop.plan.tail_channels[loop.played_rounds]
    return [
        (_shifted(note, offset + note.start), channels[index], note.start)
        for index, note in enumerate(tail_notes)
    ]


def segment_notes(db, loop: Loop):
    row = db.execute('SELECT notes FROM editions WHERE edition_id = ?', (loop.edition_id,)).fetchone()
    notes = tuple(ScoreNote.from_record(item) for item in json.loads(row['notes']))
    segment = [note for note in notes if loop.start_beat <= note.start < loop.end_beat]
    tail = [note for note in notes if note.start >= loop.end_beat]
    return segment, tail
