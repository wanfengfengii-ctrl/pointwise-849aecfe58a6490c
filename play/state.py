import json
from dataclasses import dataclass

from score.notes import ScoreNote


@dataclass(frozen=True)
class ScheduledNote:
    note: ScoreNote
    channel: int
    source_beat: int | None = None
    loop_round: int | None = None

    def to_record(self):
        return {
            'note': self.note.to_record(),
            'channel': self.channel,
            'source_beat': self.source_beat,
            'loop_round': self.loop_round,
        }

    @classmethod
    def from_record(cls, record):
        return cls(
            ScoreNote.from_record(record['note']),
            record['channel'],
            record.get('source_beat'),
            record.get('loop_round'),
        )


@dataclass(frozen=True)
class PlaybackState:
    edition_id: int
    pending: tuple[ScheduledNote, ...]


def save_playback_state(db, session_id, state):
    pending = [entry.to_record() for entry in state.pending]
    db.execute(
        '''INSERT INTO playback (session_id, edition_id, pending) VALUES (?, ?, ?)
           ON CONFLICT (session_id) DO UPDATE SET edition_id = excluded.edition_id, pending = excluded.pending''',
        (session_id, state.edition_id, json.dumps(pending)),
    )


def playback_state(db, session_id) -> PlaybackState:
    row = db.execute('SELECT edition_id, pending FROM playback WHERE session_id = ?', (session_id,)).fetchone()
    if row is None:
        raise RuntimeError('session is missing its playback plan')
    pending = tuple(ScheduledNote.from_record(item) for item in json.loads(row['pending']))
    return PlaybackState(row['edition_id'], pending)
