from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from labclause.domain import BenchReader, PublicationView, ManualRevision, canonical
from labclause.engine import BenchDesk, fixture_at, sample_actor
from labclause.lab_followup.service import prepare
from labclause.handbook_revisions.service import resolve
from labclause.clause_windows.service import retrieve
from labclause.bench_roles.service import filter_records
from labclause.answer_sources.service import rank


class CaseData(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixture = Path(__file__).resolve().parents[1] / 'sample_data' / 'lab_handbooks.json'
        cls.demo = fixture_at(fixture)

    def setUp(self):
        scratch = TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.path = Path(scratch.name) / 'ops.sqlite'
        self.desk = BenchDesk(self.path, lambda:self.demo['clock'])
        self.desk.seed(self.demo)
        self.actor = sample_actor(self.demo)
        self.request = deepcopy(self.demo['request'])
        self.frame, _ = self.desk.store.frame(self.demo['clock'])
        self.query = prepare(self.request,self.actor,self.frame,self.demo['clock'])
        self.source = resolve(self.frame,self.query)
        self.admitted, self.denials = filter_records(self.query,self.source,self.frame)
        self.offers = retrieve(self.query,self.source,self.admitted,self.frame)
        self.choice = rank(self.query,self.offers,self.source,self.frame)

    def with_state(self, **settings):
        original = self.frame
        state = deepcopy(original.data)
        state.update(settings)
        return PublicationView(ManualRevision(original.manual_release.cursor,original.manual_release.generation,original.manual_release.digest),state)

    def public_json(self, value):
        return canonical(value)
