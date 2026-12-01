from copy import deepcopy

from orchardwatch.domain import OrchardKeeper, TelemetryView
from orchardwatch.engine import OrchardDesk
from orchardwatch.frost_brief.service import inspect, prepare
from orchardwatch.patrol_intervals.service import retrieve
from orchardwatch.sensor_fit.service import filter_records
from tests.runtime_data import CaseData


class AdmissionData(CaseData):
    def release(self, **settings):
        state = deepcopy(self.frame.data)
        state.update(settings)
        return TelemetryView(self.frame.station_revision, state)

    def ask(self, **context):
        request = deepcopy(self.request)
        request['context'] = request['context'] | context
        return request


class TestChannelAdmission(AdmissionData):
    def test_receipt_records_channel_partition_and_terminal(self):
        receipt = inspect(self.request, self.actor, self.frame, self.demo['clock'])['admission']
        self.assertEqual(receipt['channel'], 'desk')
        self.assertEqual(receipt['schema'], 2)
        self.assertEqual(receipt['status'], 'admitted')
        self.assertEqual(receipt['allowed_zones'], ['riverside'])

    def test_missing_channel_partition_does_not_borrow_another_channel(self):
        policy = {'profile': {'channels': ['desk', 'legacy'],
                              'channel_contracts': {'desk': {'required_segments': ['gate']},
                                                    'legacy': {'required_segments': []}}}}
        release = self.release(config=policy)
        request = self.ask(channel='desk') | {'segments': []}
        query = prepare(request, self.actor, release, self.demo['clock'])
        self.assertEqual(query.admission.status, 'manual-review')
        self.assertIn({'reason': 'segment-prerequisite', 'missing': ['gate']},
                      query.admission.as_dict()['reasons'])
        # The other channel cannot stand in for the missing partition.
        self.assertEqual(query.admission.zones, ())
        self.assertEqual(filter_records(query, self.source, release)[0], ())

    def test_over_capacity_request_is_refused_not_truncated(self):
        release = self.release(config={'profile': {'channel_contracts': {'desk': {'max_requested': 1}}}})
        query = prepare(self.ask(channel='desk', requested=2), self.actor, release, self.demo['clock'])
        self.assertEqual(query.admission.status, 'manual-review')
        self.assertIn({'reason': 'request-over-capacity', 'requested': 2, 'capacity': 1},
                      query.admission.as_dict()['reasons'])
        self.assertEqual(retrieve(query, self.source, self.admitted, release), ())

    def test_old_terminal_keeps_partitions_it_can_still_read(self):
        # The channel's newest readings need schema 3; this terminal reports schema 2.
        policy = {'profile': {'channel_contracts': {'desk': {'schema': 3}}}}
        release = self.release(config=policy)
        query = prepare(self.ask(channel='desk'), self.actor, release, self.demo['clock'])
        self.assertEqual(query.admission.status, 'restricted')
        self.assertEqual(query.admission.readable_schema, 2)
        # Riverside records carry schema-2 signals, so they stay reachable.
        kept = {record.key for record in filter_records(query, self.source, release)[0]}
        self.assertIn('plot-a5', kept)
        self.assertEqual(query.admission.capacity, 1000)

    def test_unreadable_partition_is_dropped_by_admission(self):
        # Schema-3 readings on the riverside cannot be read by this old terminal.
        policy = {'profile': {'channel_contracts': {'desk': {'schema': 3}}}}
        release = self.release(config=policy)
        query = prepare(self.ask(channel='desk'), self.actor, release, self.demo['clock'])
        self.assertEqual(query.admission.status, 'restricted')
        kept, denials = filter_records(query, self.source, release)
        self.assertNotIn('plot-b9', {record.key for record in kept})
        self.assertGreater(denials.get('outside-channel-admission', 0), 0)
        self.assertIn('plot-a5', {record.key for record in kept})

    def test_manual_admission_yields_empty_manual_receipt(self):
        policy = {'profile': {'channel_contracts': {'desk': {'max_requested': 1}}}}
        release = self.release(config=policy)
        desk = OrchardDesk(self.path, lambda: self.demo['clock'])
        desk.store.publish(1, self.demo['clock'], lambda previous: release.data)
        result = desk.decide(self.ask(channel='desk', requested=2), self.actor)
        self.assertEqual(result['status'], 'manual-review')
        self.assertEqual(result['items'], [])
        self.assertEqual(result['admission']['status'], 'manual-review')
        self.assertEqual(result['reason'], 'channel-admission-refused')


class TestPartitionVisibility(AdmissionData):
    def test_partition_outside_request_never_becomes_candidate(self):
        # No fit constraint, so recall would otherwise reach the ridge plot.
        request = deepcopy(self.request)
        request['context'].pop('fit', None)
        query = prepare(request, self.actor, self.frame, self.demo['clock'])
        kept, denials = filter_records(query, self.source, self.frame)
        self.assertTrue(all(record.station_details.get('zone') == 'riverside' for record in kept))
        self.assertGreater(denials.get('outside-channel-admission', 0), 0)
        self.assertNotIn('plot-v2', {offer.record.key for offer in
                                     retrieve(query, self.source, kept, self.frame)})

    def test_role_scope_still_hides_restricted_plot(self):
        from orchardwatch.telemetry_history.service import resolve
        state = deepcopy(self.frame.data)
        for row in state['records']:
            if row['id'] == 'plot-b9':
                row['roles'] = ['ridge-crew']
        release = TelemetryView(self.frame.station_revision, state)
        guarded = prepare(self.request, OrchardKeeper('field-reader', frozenset({'other'}), False),
                          release, self.demo['clock'])
        visible = resolve(release, guarded)
        self.assertNotIn('plot-b9', {record.key for record in visible.records})
        self.assertIn('plot-a5', {record.key for record in visible.records})
