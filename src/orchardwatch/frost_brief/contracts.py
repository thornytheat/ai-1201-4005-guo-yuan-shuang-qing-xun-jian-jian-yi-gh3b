from dataclasses import dataclass
from typing import NamedTuple
from ..domain import InputError, integer, object_value, rows, string_set, terms, wording


@dataclass(frozen=True)
class ChannelAdmission:
    """What a request may reach, decided from channel, terminal schema and partition."""

    channel: str
    schema: int
    requested: int
    capacity: int | None
    status: str
    zones: tuple[str, ...] | None
    readable_schema: int | None
    reasons: tuple[dict, ...] = ()

    @property
    def manual(self):
        return self.status == 'manual-review'

    def allows(self, record):
        if self.manual:
            return False
        if self.zones is not None and record.station_details.get('zone') not in self.zones:
            return False
        if self.readable_schema is not None:
            observed = record.station_details.get('signal_schema')
            if observed is not None and observed > self.readable_schema:
                return False
        return True

    def as_dict(self):
        return {'channel': self.channel, 'schema': self.schema, 'requested': self.requested,
                'capacity': self.capacity, 'status': self.status,
                'allowed_zones': None if self.zones is None else list(self.zones),
                'readable_schema': self.readable_schema,
                'reasons': [dict(reason) for reason in self.reasons]}


def channel_admission(profile, rules):
    zones = (profile.zone,) if profile.zone else None
    contracts = object_value(rules.get('channel_contracts', {}), 'channel contracts')
    definition = contracts.get(profile.channel)
    if definition is None:
        return ChannelAdmission(profile.channel, profile.schema, profile.requested, None,
                                'admitted', zones, None)
    item = object_value(definition, 'channel contract')
    schema = integer(item.get('schema', 1), 'channel schema', 1, 32)
    capacity = integer(item.get('max_requested', 1000), 'channel demand cap', 1, 1000)
    required = string_set(item.get('required_segments', []), 'required segments')
    missing = sorted(required - profile.segments)
    if missing:
        # The channel's own prerequisite partition is absent.  Do not borrow another
        # channel's candidates: stop the ticket for a human instead.
        return ChannelAdmission(profile.channel, profile.schema, profile.requested, capacity,
                                'manual-review', (), None,
                                ({'reason': 'segment-prerequisite', 'missing': missing},))
    if profile.requested > capacity:
        # Over-capacity demand is refused explicitly rather than quietly truncated.
        return ChannelAdmission(profile.channel, profile.schema, profile.requested, capacity,
                                'manual-review', (), None,
                                ({'reason': 'request-over-capacity',
                                  'requested': profile.requested, 'capacity': capacity},))
    if schema > profile.schema:
        # An old terminal keeps the partitions whose signal schema it can still read.
        return ChannelAdmission(profile.channel, profile.schema, profile.requested, capacity,
                                'restricted', zones, profile.schema,
                                ({'reason': 'client-schema-too-old', 'required_schema': schema},))
    return ChannelAdmission(profile.channel, profile.schema, profile.requested, capacity,
                            'admitted', zones, None)


class Expansion(NamedTuple):
    words: tuple[str, ...]
    intake_alerts: tuple[str, ...]

    @classmethod
    def keep(cls, text, *errors):
        return cls(terms(text),errors)

    def extend(self, *additions):
        accepted = list(self.words)
        accepted.extend(additions)
        return self._replace(words=tuple(dict.fromkeys(accepted)))


@dataclass(frozen=True, order=True)
class Window:
    start: int
    stop: int

    @classmethod
    def parse(cls, submitted, label):
        bounds = rows(submitted,label,2)
        if len(bounds) != 2:
            raise InputError('both times required for '+label)
        mark = cls(*(integer(edge,label) for edge in bounds))
        if mark.stop <= mark.start:
            raise InputError('non-increasing times for '+label)
        return mark

    def overlap(self, counterpart):
        starts = self.start if self.start>counterpart.start else counterpart.start
        ends = counterpart.stop if self.stop>counterpart.stop else self.stop
        return max(ends-starts,0)

    def intersects(self, counterpart):
        return self.overlap(counterpart) != 0


def configured(frame, key):
    policy = frame.data.get('config',{})
    return object_value(policy.get(key,{}),key)



def cleaned_words(values, label):
    submitted = rows(values,label,24)
    return tuple(piece for term in submitted for piece in terms(wording(term,label,100)))


class QueryBudget(NamedTuple):
    raw_terms: int
    rewritten_terms: int
    regional: bool

    @classmethod
    def for_search(cls, release):
        options = configured(release,'query_budget')
        lower = integer(options.get('text_tokens',100),'source word limit',1,200)
        upper = integer(options.get('expanded_tokens',180),'expansion word limit',1,400)
        return cls(lower,upper,options.get('cross_zone',True) is not True)

    def enforce(self, synopsis, rewritten, parsed):
        if parsed > self.raw_terms:
            raise InputError('query has too many source terms')
        if self.rewritten_terms < len(rewritten.words):
            raise InputError('too many terms after applying rules')
        region = synopsis.patrol_settings.get('zone')
        if self.regional and region and ('zone:'+region) not in synopsis.actor.roles:
            raise InputError('search area is outside actor scope')


from ..domain import bounded_range, classified_labels, number, working_window


def operating_context(submitted):
    checked = dict(submitted)
    if 'schema' in submitted:
        schema = submitted['schema']
        checked['schema'] = integer(schema, 'schema', 1, 32)
    if 'fit' in submitted:
        fit = submitted['fit']
        checked['fit'] = wording(fit, 'fit', 80)
    if 'window' in submitted:
        window = submitted['window']
        checked['window'] = working_window(window, 'window', 60, 86400)
    if 'priority_confidence' in submitted:
        priority_confidence = submitted['priority_confidence']
        checked['priority_confidence'] = number(priority_confidence, 'priority confidence', 0, 1)
    if 'zone' in submitted:
        zone = submitted['zone']
        checked['zone'] = wording(zone, 'zone', 80)
    if 'channel' in submitted:
        channel = submitted['channel']
        checked['channel'] = wording(channel, 'channel', 60)
    if 'max_recheck_seconds' in submitted:
        max_recheck_seconds = submitted['max_recheck_seconds']
        checked['max_recheck_seconds'] = integer(max_recheck_seconds, 'max recheck seconds', 1, 86400)
    if 'minimum_coverage' in submitted:
        minimum_coverage = submitted['minimum_coverage']
        checked['minimum_coverage'] = number(minimum_coverage, 'minimum coverage', 0, 1)
    return checked
