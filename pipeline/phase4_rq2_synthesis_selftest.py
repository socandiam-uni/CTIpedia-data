"""Regression checks for evidence scoping and conservative stage mapping; no API calls."""
import unittest
from phase4_rq2_build_intelligence_production_model import actor_artifact_rows, scoped_evidence, stage_witnesses

CREATION=('creation_transformation','cti_artifact'); SHARING=('cti_artifact','circulation_sharing'); USE=('circulation_sharing','situated_use_judgment'); RETURN=('outcome','feedback_learning'); RESULT=('action_decision','outcome'); REQ=('requirements_direction','creation_transformation')
def rel(source,kind,target,st='system',tt='artifact',atom='A1',**kw):
 return dict(source=source,relation=kind,target=target,source_type=st,target_type=tt,evidence_atom_ids=[atom],**kw)
def process(*rs,**kw):
 return dict(process_relations=list(rs),domains_present=['creation','sharing','usage'],actors=[],intended_consumers=[],artifacts=[],**kw)
def joined():
 return process(rel('producer','produces','report'),rel('producer','shares','consumer',tt='system',atom='A2'),rel('consumer','uses','report',atom='A3'))
class SynthesisChecks(unittest.TestCase):
 def test_relation_scoping(self):
  r=scoped_evidence(dict(record_id='paper',evidence_atom_ids=['A1'],evidence_atom_refs=['paper#A1','paper#A2']))
  self.assertEqual(r['evidence_atom_refs'],['paper#A1'])
 def test_merged_actor_scoping(self):
  base=dict(record_id='paper',evidence_atom_refs=['paper#A1','paper#A2','paper#A9'])
  rows,_=actor_artifact_rows(base,process(rel('a','produces','b'),rel('a','produces','b',atom='A2')))
  self.assertEqual(len(rows),1);self.assertEqual(rows[0]['evidence_atom_refs'],['paper#A1','paper#A2'])
 def test_copresence_stays_separate(self):
  p=process(rel('a','produces','b'));p['actors']=['unlinked'];p['artifacts']=['b']
  _,co=actor_artifact_rows(dict(record_id='p',evidence_atom_refs=['p#A9']),{**p,'evidence_atom_ids':['A9']})
  self.assertEqual(co[0]['basis'],'co_occurrence_in_instance_only')
 def test_raw_input_consumption_not_sharing(self):
  self.assertNotIn(USE,stage_witnesses(process(rel('Linebacker','consumes','network flow data'))))
 def test_unrelated_sharing_not_enough(self):
  self.assertNotIn(USE,stage_witnesses(process(rel('a','shares','b',tt='system'),rel('c','uses','report'))))
 def test_explicit_join(self):
  w=stage_witnesses(joined());self.assertIn(USE,w);self.assertIn(SHARING,w)
  self.assertEqual(w[USE][0]['relation_indices'],[1,2,3]);self.assertEqual(w[USE][0]['evidence_atom_ids'],['A1','A2','A3'])
 def test_different_artifacts_not_joined(self):
  p=joined();p['process_relations'][2]['target']='different report';self.assertNotIn(USE,stage_witnesses(p))
 def test_ambiguous_common_artifacts_not_joined(self):
  p=joined();p['process_relations'] += [rel('producer','produces','other'),rel('consumer','uses','other')]
  self.assertNotIn(USE,stage_witnesses(p))
 def test_exact_names_not_fuzzy(self):
  p=joined();p['process_relations'][2]['target']='report variant';self.assertNotIn(USE,stage_witnesses(p))
 def test_case_whitespace_normalization(self):
  p=joined();p['process_relations'][2]['target']=' REPORT  ';self.assertIn(USE,stage_witnesses(p))
 def test_direction_matters(self):
  p=joined();p['process_relations'][1].update(source='consumer',target='producer');self.assertNotIn(USE,stage_witnesses(p))
 def test_exchange_can_reverse(self):
  p=joined();p['process_relations'][1].update(source='consumer',target='producer',relation='exchanges');self.assertIn(USE,stage_witnesses(p))
 def test_missing_domain(self):
  p=joined();p['domains_present']=['creation','usage'];self.assertNotIn(USE,stage_witnesses(p))
 def test_no_evidence_no_transition(self):
  p=joined();p['process_relations'][1]['evidence_atom_ids']=[];self.assertNotIn(USE,stage_witnesses(p))
 def test_explicit_artifact_and_recipient(self):
  p=process(rel('report','shares','consumer',st='artifact',tt='system'),rel('consumer','uses','report'))
  self.assertIn(USE,stage_witnesses(p))
 def test_unspecified_recipient_not_invented(self):
  p=process(rel('sender','shares','report'),rel('some user','uses','report'))
  self.assertIn(SHARING,stage_witnesses(p));self.assertNotIn(USE,stage_witnesses(p))
 def test_requirement_must_target_creator(self):
  p=process(rel('question','directs','creator',st='requirement',tt='system'),rel('creator','produces','report'));self.assertIn(REQ,stage_witnesses(p))
  p['process_relations'][0]['target']='someone else';self.assertNotIn(REQ,stage_witnesses(p))
 def test_generic_governance_not_requirement(self):
  p=process(rel('policy team','governs','creator',st='actor',tt='system'),rel('creator','produces','report'));self.assertNotIn(REQ,stage_witnesses(p))
 def test_outcome_requires_decision_link(self):
  p=process(rel('report','produces_outcome','effect',st='artifact',tt='outcome'));self.assertNotIn(RESULT,stage_witnesses(p))
  p['process_relations'].append(rel('CTI','supports_decision','report',st='artifact',tt='outcome'));self.assertIn(RESULT,stage_witnesses(p))
 def test_validation_is_not_outcome_feedback(self):
  p=process(rel('tool','validates','report'),feedback_status='strict',feedback_sources=['review'],feedback_mechanisms=['validation'],feedback_target='report')
  self.assertNotIn(RETURN,stage_witnesses(p))
 def test_strict_return_from_explicit_outcome(self):
  p=process(rel('tool','produces','report'),rel('report','produces_outcome','result',st='artifact',tt='outcome'),rel('result','feeds_back_to','tool',st='outcome',tt='system'),feedback_status='strict',feedback_sources=['result'],feedback_mechanisms=['update'],feedback_target='tool')
  self.assertIn(RETURN,stage_witnesses(p));p['feedback_status']='mention_only';self.assertNotIn(RETURN,stage_witnesses(p))
 def test_return_target_must_match(self):
  p=process(rel('tool','produces','report'),rel('report','produces_outcome','result',st='artifact',tt='outcome'),rel('result','feeds_back_to','other tool',st='outcome',tt='system'),feedback_status='strict',feedback_sources=['result'],feedback_mechanisms=['update'],feedback_target='tool')
  self.assertNotIn(RETURN,stage_witnesses(p))
if __name__=='__main__':unittest.main()
