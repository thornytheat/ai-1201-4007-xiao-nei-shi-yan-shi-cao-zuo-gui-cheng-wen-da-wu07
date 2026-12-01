from dataclasses import dataclass, field
from ..domain import InputError, ManualSection, integer, object_value, rows, wording


@dataclass(frozen=True)
class Mutation:
    key: str
    action: str
    recorded: int
    raw: dict
    event: dict = field(default_factory=dict)

    @classmethod
    def decode(cls, entry):
        item = object_value(entry, 'delta event')
        kind = wording(item.get('action', ''), 'action', 16)
        body = object_value(item.get('record', {}), 'delta record')
        key = wording(item.get('id', body.get('id', '')), 'id', 80)
        if kind not in ('upsert', 'withdraw') or not key:
            raise InputError('delta requires id and upsert or withdraw')
        when = integer(item.get('at', body.get('updated', 0)), 'event time')
        if kind == 'upsert':
            if body.get('id', key) != key:
                raise InputError('event id does not match record id')
            body = body | {'id':key,'updated':when}
            body = validated_record(body)
        return cls(key, kind, when, body, item)


def catalogue(raw):
    display = []
    errors = []
    for position, item in enumerate(rows(raw, 'source records')):
        try:
            normalized = validated_record(item)
        except InputError as issue:
            errors.append(f'row {position + 1}: {issue}')
        else:
            display.append(normalized)
    return display, errors


def patch_options(current, payload):
    config = object_value(payload.get('config', current.get('config', {})), 'config')
    settings = {'config':config}
    for key in ('rules', 'holds','signals','exposures','campaigns'):
        settings[key] = rows(payload.get(key, current.get(key, [])), key)
    return settings


from ..domain import bounded_range, classified_labels, number, working_window


def catalogue_metadata(submitted):
    checked = {key:value for key,value in submitted.items() if not key.startswith('_')}
    if 'section' in submitted:
        section = submitted['section']
        checked['section'] = wording(section, 'section', 120)
    if 'authority' in submitted:
        authority = submitted['authority']
        checked['authority'] = wording(authority, 'authority', 96)
    if 'all_roles' in submitted:
        all_roles = submitted['all_roles']
        checked['all_roles'] = classified_labels(all_roles, 'all roles', 24)
    if 'deny_roles' in submitted:
        deny_roles = submitted['deny_roles']
        checked['deny_roles'] = classified_labels(deny_roles, 'deny roles', 24)
    if 'permitted_use' in submitted:
        permitted_use = submitted['permitted_use']
        checked['permitted_use'] = classified_labels(permitted_use, 'permitted use', 24)
    if 'release' in submitted:
        release = submitted['release']
        checked['release'] = wording(release, 'release', 128)
    if 'embargo_until' in submitted:
        embargo_until = submitted['embargo_until']
        checked['embargo_until'] = integer(embargo_until, 'embargo until', 0, 4503599627370496)
    if 'regions' in submitted:
        regions = submitted['regions']
        checked['regions'] = classified_labels(regions, 'regions', 24)
    if 'related_sections' in submitted:
        related_sections = submitted['related_sections']
        checked['related_sections'] = classified_labels(related_sections, 'related sections', 24)
    return checked


def validated_record(raw):
    parsed = ManualSection.parse(raw)
    return dict(raw, **{'meta':catalogue_metadata(parsed.manual_metadata)})
