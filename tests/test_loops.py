from tests.support import HTTPFixture, note


class LoopTests(HTTPFixture):
    def loop(self, session, end_beat=4, rounds=2):
        return self.client.post('/loop', session_id=session, end_beat=end_beat, rounds=rounds)

    def stop(self, session, loop):
        return self.client.post('/stop_loop', session_id=session, loop_id=loop['loop_id'])

    def advance(self, session, beats):
        return {beat: self.beat(session, beat) for beat in beats}

    def _exit_score(self):
        return self.freeze(
            note('A', 1, 0),
            note('P', 1, 20, 20, 20, 20, 20),
            note('Q', 3, 20, 20, 20),
            note('T', 4, -20),
        )

    def test_round_marks_and_resume(self):
        session = self.open(self._exit_score())
        self.beat(session, 1)
        loop = self.loop(session, 4, 2)
        self.assertEqual(loop['first_beat'], 2)
        outputs = self.advance(session, (2, 3, 4, 5, 6))
        for beat in (2, 3):
            self.assertEqual(outputs[beat]['loop'], {'loop_id': loop['loop_id'], 'round': 1})
        for beat in (4, 5):
            self.assertEqual(outputs[beat]['loop'], {'loop_id': loop['loop_id'], 'round': 2})
        self.assertEqual(outputs[6]['loop'], {'loop_id': loop['loop_id'], 'resumed': True})
        tail = [(beat, a['note_id']) for beat, out in outputs.items() for a in out['attacks'] if a['note_id'] == 'T']
        self.assertEqual(tail, [(6, 'T')])

    def test_exit_after_first_round(self):
        session = self.open(self._exit_score())
        self.beat(session, 1)
        loop = self.loop(session, 4, 2)
        self.advance(session, (2, 3))
        self.assertEqual(self.stop(session, loop)['resume_beat'], 4)
        outputs = self.advance(session, (4, 5, 6))
        self.assertEqual(outputs[4]['loop'], {'loop_id': loop['loop_id'], 'resumed': True})
        self.assertEqual([(a['note_id'], a['channel']) for a in outputs[4]['attacks']], [('T', 1)])
        report = self.finish(session)
        self.assertEqual(report['loop'], {'loop_id': loop['loop_id'], 'resume_beat': 4})
        attacks = [e['data'] for e in report['events'] if e['kind'] == 'attack' and e['data']['note_id'] == 'Q']
        self.assertEqual(len(attacks), 1)
        self.assertEqual(attacks[0]['origin']['source_beat'], 3)
        self.assertEqual(attacks[0]['origin']['loop_round'], 1)
        tail_attack = next(e['data'] for e in report['events'] if e['kind'] == 'attack' and e['data']['note_id'] == 'T')
        self.assertEqual((tail_attack['beat'], tail_attack['origin']['source_beat']),
                         (4, 4))
        self.assertIsNone(tail_attack['origin']['loop_round'])

    def test_three_rounds_full(self):
        session = self.open(self._exit_score())
        self.beat(session, 1)
        loop = self.loop(session, 4, 3)
        outputs = self.advance(session, (2, 3, 4, 5, 6, 7, 8, 9, 10))
        self.assertEqual(outputs[8]['loop'], {'loop_id': loop['loop_id'], 'resumed': True})
        report = self.finish(session)
        self.assertEqual(report['loop']['resume_beat'], 8)
        q = [e['data'] for e in report['events'] if e['kind'] == 'attack' and e['data']['note_id'] == 'Q']
        self.assertEqual([(a['beat'], a['origin']['loop_round']) for a in q], [(3, 1), (5, 2), (7, 3)])

    def test_three_rounds_exit_from_second(self):
        session = self.open(self._exit_score())
        self.beat(session, 1)
        loop = self.loop(session, 4, 3)
        outputs = self.advance(session, (2, 3, 4, 5))
        self.assertEqual(outputs[5]['loop'], {'loop_id': loop['loop_id'], 'round': 2})
        self.assertEqual(self.stop(session, loop)['resume_beat'], 6)
        outputs = self.advance(session, (6, 7, 8))
        self.assertEqual(outputs[6]['loop'], {'loop_id': loop['loop_id'], 'resumed': True})
        report = self.finish(session)
        q = [e['data'] for e in report['events'] if e['kind'] == 'attack' and e['data']['note_id'] == 'Q']
        self.assertEqual([(a['beat'], a['origin']['loop_round']) for a in q], [(3, 1), (5, 2)])

    def test_no_room_rejected(self):
        score = self.freeze(
            note('A', 1, 0),
            note('P', 1, 20, 20, 20, 20, 20),
            note('Q', 3, 30, 20, 40),
            note('T', 4, 20),
        )
        session = self.open(score)
        self.beat(session, 1)
        self.assert_api_error(409, 'no_channel_assignment', '/loop', session_id=session, end_beat=4, rounds=2)
        outputs = self.advance(session, range(2, 6))
        self.assertEqual([(a['note_id'], a['beat']) for out in outputs.values() for a in out['attacks']],
                         [('Q', 3), ('T', 4)])

    def test_single_use_and_stop_rules(self):
        session = self.open(self._exit_score())
        self.beat(session, 1)
        loop = self.loop(session, 4, 2)
        self.assert_api_error(409, 'loop_already_used', '/loop', session_id=session, end_beat=4, rounds=2)
        self.assert_api_error(409, 'loop_not_started', '/stop_loop', session_id=session, loop_id=loop['loop_id'])
        self.beat(session, 2)
        other = self.open(self._exit_score())
        self.assert_api_error(404, 'loop_not_found', '/stop_loop', session_id=other, loop_id=loop['loop_id'])
        self.stop(session, loop)
        self.assert_api_error(409, 'loop_already_cancelled', '/stop_loop',
                              session_id=session, loop_id=loop['loop_id'])

    def test_final_round_cannot_cancel(self):
        session = self.open(self._exit_score())
        self.beat(session, 1)
        loop = self.loop(session, 4, 2)
        self.advance(session, (2, 3, 4))
        self.assert_api_error(409, 'loop_final_round', '/stop_loop',
                              session_id=session, loop_id=loop['loop_id'])

    def test_active_loop_blocks_change_and_close(self):
        original = self._exit_score()
        candidate = self.freeze(note('Q', 2, 20, -20))
        session = self.open(original)
        self.beat(session, 1)
        loop = self.loop(session, 4, 2)
        self.assert_api_error(409, 'loop_active', '/change',
                              session_id=session, edition_id=candidate, beat=3)
        self.assert_api_error(409, 'loop_active', '/close', session_id=session)
        self.beat(session, 2)
        # after resume a changeover is allowed again
        outputs = self.advance(session, (3, 4, 5, 6))
        self.assertEqual(outputs[5]['loop'], {'loop_id': loop['loop_id'], 'round': 2})
        self.assertEqual(outputs[6]['loop'], {'loop_id': loop['loop_id'], 'resumed': True})
        change = self.change(session, candidate, beat=7)
        self.assertEqual(change['status'], 'pending')

    def test_pending_change_blocks_loop(self):
        original, candidate = self.fixtures('compatible')
        session = self.open(original)
        self.beat(session, 1)
        self.change(session, candidate, beat=3)
        self.assert_api_error(409, 'change_pending', '/loop', session_id=session, end_beat=5, rounds=2)

    def test_loop_rejects_invalid_arguments(self):
        session = self.open(self._exit_score())
        self.beat(session, 1)
        self.assert_api_error(400, 'invalid_request', '/loop', session_id=session, end_beat=4, rounds=4)
        self.assert_api_error(400, 'invalid_request', '/loop', session_id=session, end_beat=2, rounds=2)

    def test_released_round_continues_later_round(self):
        session = self.open(self._exit_score())
        self.beat(session, 1)
        loop = self.loop(session, 4, 2)
        first = self.beat(session, 2)
        second = self.beat(session, 3)
        first_q = next(a for a in second['attacks'] if a['note_id'] == 'Q')
        self.release(session, first_q['touch_id'])
        third = self.beat(session, 4)
        fourth = self.beat(session, 5)
        second_q = next(a for a in fourth['attacks'] if a['note_id'] == 'Q')
        self.assertNotEqual(first_q['touch_id'], second_q['touch_id'])
        self.assertNotIn(first_q['touch_id'], {v['touch_id'] for v in fourth['frame']['voices']})
        self.advance(session, (6, 7, 8))
        report = self.finish(session)
        q = [e['data'] for e in report['events'] if e['kind'] == 'attack' and e['data']['note_id'] == 'Q']
        self.assertEqual([a['origin']['source_beat'] for a in q], [3, 3])
        self.assertEqual([a['origin']['loop_round'] for a in q], [1, 2])

    def test_loop_survives_service_restart(self):
        session = self.open(self._exit_score())
        self.beat(session, 1)
        loop = self.loop(session, 4, 2)
        self.advance(session, (2, 3))
        self.stop(session, loop)
        from desk.storage import RehearsalStore
        RehearsalStore(self.path).initialize()
        RehearsalStore(self.path).initialize()
        outputs = self.advance(session, (4, 5, 6))
        self.assertEqual(outputs[4]['loop'], {'loop_id': loop['loop_id'], 'resumed': True})
        report = self.finish(session)
        self.assertEqual(report['loop'], {'loop_id': loop['loop_id'], 'resume_beat': 4})
        self.assertEqual(self.client.get('/report', report_id=report['report_id']), report)
