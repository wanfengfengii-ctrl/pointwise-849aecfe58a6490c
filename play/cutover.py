from dataclasses import dataclass

from clock.attacks import Attack, record_attack
from clock.beats import commit_beat, require_next
from clock.inputs import record_input
from clock.releases import Release, record_natural_stop
from desk.handoff import ChangeoverOffer
from desk.storage import BusinessError
from play.allocation import allocate_notes
from play.channels import PlaybackFrame, emit_beat
from play.loops import active_loop, mark_resumed, round_instance, segment_notes, tail_schedule
from play.state import PlaybackState, ScheduledNote, playback_state, save_playback_state
from play.voices import active_voices, start_voice
from score.editions import Edition


@dataclass(frozen=True)
class ChangeoverDecision:
    change_id: int
    session_id: int
    edition_id: int
    beat: int
    sequence: int
    status: str
    effective_edition_id: int
    reason: str | None


@dataclass(frozen=True)
class BeatResult:
    frame: PlaybackFrame
    attacks: list[Attack]
    stops: list[Release]
    change: ChangeoverDecision | None
    loop: dict | None = None


def _schedule(notes, channels):
    return tuple(ScheduledNote(note, channel) for note, channel in zip(notes, channels, strict=True))


def start_playback(db, session_id, edition: Edition) -> PlaybackState:
    assignment = allocate_notes(edition.notes)
    if assignment is None:
        raise BusinessError(409, 'unplayable_score', 'initial edition cannot play on two channels')
    state = PlaybackState(edition.edition_id, _schedule(edition.notes, assignment.channels))
    save_playback_state(db, session_id, state)
    return state


def record_source(db, touch_id, source_beat, loop_round):
    db.execute(
        'INSERT INTO attack_sources (touch_id, source_beat, loop_round) VALUES (?, ?, ?)',
        (touch_id, source_beat, loop_round),
    )


def _decide_change(db, session_id, beat, state, offer, sounding):
    if (offer.session_id, offer.target_beat) != (session_id, beat):
        raise RuntimeError('offer belongs to another execution boundary')
    if any(note.start < beat for note in offer.notes):
        raise RuntimeError('offer includes a previously scheduled start')

    carried = tuple(voice.note for voice in sounding)
    fixed = {index: voice.channel for index, voice in enumerate(sounding)}
    assignment = allocate_notes(carried + offer.notes, fixed=fixed, from_beat=beat)
    outcome, reason = 'rejected', 'no_channel_assignment'
    if assignment is not None:
        state = PlaybackState(offer.edition_id, _schedule(offer.notes, assignment.channels[len(carried):]))
        outcome, reason = 'applied', None
    entry = record_input(db, session_id, beat, 'changeover')
    decision = ChangeoverDecision(
        offer.change_id, session_id, offer.edition_id, beat, entry.sequence, outcome, state.edition_id, reason,
    )
    return state, decision


def _attack_note(db, session_id, beat, edition_id, note, channel, source_beat=None, loop_round=None):
    attack = record_attack(db, session_id, beat, edition_id, note.note_id, channel)
    if source_beat is not None:
        record_source(db, attack.touch_id, source_beat, loop_round)
    return attack, start_voice(db, attack, note)


def _loop_step(db, session_id, beat, loop, sounding):
    """Attacks and pending replacements contributed by the loop at this beat."""
    segment, tail = segment_notes(db, loop)
    if beat < loop.tail_start:
        round_index = 1 + (beat - loop.start_beat) // loop.length
        channels = loop.plan.round_channels[round_index - 1]
        attacks = []
        for index, note in enumerate(segment):
            shifted = round_instance(loop, note, round_index)
            if shifted.start == beat:
                attack, voice = _attack_note(
                    db, session_id, beat, loop.edition_id, shifted, channels[index],
                    source_beat=note.start, loop_round=round_index,
                )
                attacks.append(attack)
                sounding.append(voice)
        return attacks, (), {'loop_id': loop.loop_id, 'round': round_index}

    mark_resumed(db, loop, beat)
    attacks, remaining = [], []
    for shifted, channel, source_beat in tail_schedule(loop, tail):
        if shifted.start == beat:
            attack, voice = _attack_note(
                db, session_id, beat, loop.edition_id, shifted, channel, source_beat=source_beat,
            )
            attacks.append(attack)
            sounding.append(voice)
        else:
            remaining.append(ScheduledNote(shifted, channel, source_beat=source_beat))
    return attacks, tuple(remaining), {'loop_id': loop.loop_id, 'resumed': True}


def advance_beat(db, session_id, beat, offer: ChangeoverOffer | None = None) -> BeatResult:
    position = require_next(db, session_id, beat)
    state = playback_state(db, session_id)
    sounding, stops = [], []
    for voice in active_voices(db, session_id):
        if voice.note.end == beat:
            stops.append(record_natural_stop(db, voice, beat))
        else:
            sounding.append(voice)

    decision = None
    if offer is not None:
        state, decision = _decide_change(db, session_id, beat, state, offer, sounding)

    loop = active_loop(db, session_id)
    loop_meta = None
    if loop is not None:
        attacks, remaining, loop_meta = _loop_step(db, session_id, beat, loop, sounding)
    else:
        attacks, remaining = [], []
        for entry in state.pending:
            if entry.note.start == beat:
                attack, voice = _attack_note(
                    db, session_id, beat, state.edition_id, entry.note, entry.channel,
                    source_beat=entry.source_beat, loop_round=entry.loop_round,
                )
                attacks.append(attack)
                sounding.append(voice)
            else:
                remaining.append(entry)

    frame = emit_beat(db, session_id, beat, state.edition_id, sounding)
    save_playback_state(db, session_id, PlaybackState(state.edition_id, tuple(remaining)))
    commit_beat(db, position)
    return BeatResult(frame, attacks, stops, decision, loop_meta)


def playback_finished(db, session_id) -> bool:
    return not playback_state(db, session_id).pending
