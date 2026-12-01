from ..domain import InputError, integer, string_set, wording
from .contracts import Admission


def allowed(record, query, config):
    roles = query.actor.roles
    additional = string_set(record.manual_metadata.get('all_roles', []), 'mandatory scope')
    excluded = string_set(record.manual_metadata.get('deny_roles', []), 'excluded scope')
    if excluded & roles or not additional <= roles:
        return Admission.deny(record.key, 'scope-excluded')
    restricted_until = integer(record.manual_metadata.get('embargo_until', 0), 'embargo')
    if restricted_until > query.at:
        return Admission.deny(record.key, 'embargo-active')
    distribution = string_set(record.manual_metadata.get('regions', []), 'territories')
    requested = wording(query.question_scope.get('zone', ''), 'delivery region', 64)
    if distribution and requested not in distribution:
        return Admission.deny(record.key, 'region-excluded')
    permitted_use = string_set(record.manual_metadata.get('permitted_use', []), 'released use')
    use = wording(query.question_scope.get('purpose', ''), 'requested use', 80)
    if permitted_use and use not in permitted_use:
        return Admission.deny(record.key, 'purpose-excluded')
    release = record.manual_metadata.get('release', '')
    if record.manual_metadata.get('requires_release') and not wording(release, 'release id', 128):
        return Admission.deny(record.key, 'release-not-signed')
    return Admission.permit(record.key, authorized_use=use)


def explain_constraints(query, records):
    releases = set()
    intents = set()
    for record in records:
        release = record.manual_metadata.get('release')
        if isinstance(release,str) and release:
            releases.add(release)
        try:
            intents.update(string_set(record.manual_metadata.get('permitted_use',[]),'approved purpose'))
        except InputError:
            continue
    earliest_expiry = min((rec.until for rec in records),default=None)
    return {'current_releases':len(releases),'earliest_expiry':earliest_expiry,
            'permitted_purposes':sorted(intents), 'effective_roles':len(query.actor.roles)}




def extra_gate(brief, clause):
    accepted = brief.get('required_sections',[])
    if accepted and clause.get('section') not in accepted:
        return 'outside-asked-procedure-section'
    return ''
