"""Regressions for typed consumer identities in final integration; entirely local."""
import unittest
from phase4_build_cross_rq_integration import _instance_links
from review_guides import infer_file_role
def relation(source='SOC analysts',kind='uses',target='CTI',st='actor',tt='artifact',atoms=None,**kw):
 return dict(source=source,relation=kind,target=target,source_type=st,target_type=tt,evidence_atom_ids=['A1'] if atoms is None else atoms,**kw)
def instance(*rels,consumer='SOC analysts',**kw):
 p=dict(process_instance_id='p:P001',evidence_atom_ids=['A1'],intended_consumers=[consumer],information_requirements=['question'],requirement_types=[],outcomes=['claimed benefit'],process_relations=list(rels));p.update(kw);return p
def links(p):return _instance_links({'rq2_process_instances':[p]})
class ConsumerLinks(unittest.TestCase):
 def test_exact_actor(self):self.assertEqual(links(instance(relation())),{'requirement_consumer_use':['p:P001'],'consumer_use_outcome':['p:P001']})
 def test_system_consumer(self):self.assertTrue(links(instance(relation('SIEM',kind='consumes',st='system'),consumer='SIEM'))['consumer_use_outcome'])
 def test_case_whitespace(self):self.assertTrue(links(instance(relation(' soc   ANALYSTS  ')))['requirement_consumer_use'])
 def test_cti_artifact_is_not_cti_consumer(self):
  p=instance(relation('CTI','supports_decision','countermeasures','artifact','outcome'),relation('dissemination','consumes','CTI','activity'),consumer='CTI consumers')
  self.assertEqual(links(p),{'requirement_consumer_use':[],'consumer_use_outcome':[]})
 def test_misp_result_is_not_consumer(self):
  p=instance(relation('MISP event','causes_action','propagate event to interconnected MISP instances','artifact','outcome'),consumer='connected MISP instances');self.assertFalse(any(links(p).values()))
 def test_deployment_is_not_use(self):
  p=instance(relation('OpenIOC records','causes_action','deployment to security mechanisms','artifact','outcome'),consumer='security mechanisms');self.assertFalse(any(links(p).values()))
 def test_coordination_is_not_use(self):
  p=instance(relation('assessment','causes_action','coordination with monitoring teams','activity','outcome'),consumer='monitoring teams');self.assertFalse(any(links(p).values()))
 def test_partial_names_do_not_match(self):
  p=instance(relation('SOC analysts in another team'));self.assertFalse(any(links(p).values()))
 def test_wrong_source_role(self):
  p=instance(relation(st='artifact'));self.assertFalse(any(links(p).values()))
 def test_activity_is_not_consumer_agent(self):
  p=instance(relation(st='activity'));self.assertFalse(any(links(p).values()))
 def test_wrong_target_role(self):
  p=instance(relation(tt='outcome'));self.assertFalse(any(links(p).values()))
 def test_missing_types_do_not_verify(self):
  r=relation();r.pop('source_type');r.pop('target_type');self.assertFalse(any(links(instance(r)).values()))
 def test_missing_relation_atoms(self):self.assertFalse(any(links(instance(relation(atoms=[]))).values()))
 def test_missing_instance_atoms(self):self.assertFalse(any(links(instance(relation(),evidence_atom_ids=[])).values()))
 def test_missing_instance_id(self):self.assertFalse(any(links(instance(relation(),process_instance_id='')).values()))
 def test_missing_consumer(self):self.assertFalse(any(links(instance(relation(),intended_consumers=[])).values()))
 def test_role_mismatch_rejected(self):self.assertFalse(any(links(instance(relation(role_mismatch=True))).values()))
 def test_producer_only_not_use(self):self.assertFalse(any(links(instance(relation(kind='produces'))).values()))
 def test_requirement_stays_instance_local(self):
  a=instance(relation(),information_requirements=[],requirement_types=[],outcomes=[]);b=instance(process_instance_id='p:P002')
  self.assertFalse(any(_instance_links({'rq2_process_instances':[a,b]}).values()))
 def test_valid_other_instance_retained(self):
  a=instance(relation('CTI','supports_decision','do action','artifact','outcome'),consumer='CTI consumers');b=instance(relation(),process_instance_id='p:P002')
  self.assertEqual(_instance_links({'rq2_process_instances':[a,b]}),{'requirement_consumer_use':['p:P002'],'consumer_use_outcome':['p:P002']})
 def test_multiple_uses_count_instance_once(self):
  self.assertEqual(links(instance(relation(),relation(target='other CTI')))['consumer_use_outcome'],['p:P001'])
 def test_requirement_without_outcome(self):
  p=instance(relation(),outcomes=[]);self.assertEqual(links(p),{'requirement_consumer_use':['p:P001'],'consumer_use_outcome':[]})
 def test_integration_guide_not_rq1(self):
  self.assertIn('phase4_cross_rq_integration_review.xlsx',infer_file_role('ctipedia_rq1_rq2_rq3_integration_matrix.xlsx')['action'])
 def test_relational_report_guide(self):
  self.assertIn('phase4_cross_rq_integration_review.xlsx',infer_file_role('ctipedia_relational_intelligence_evidence_matrix.xlsx')['action'])
 def test_rq1_guide_unchanged(self):self.assertIn('phase4_rq1_concept_matrix_review.xlsx',infer_file_role('rq1_example.xlsx')['action'])
 def test_rq2_guide_unchanged(self):self.assertIn('phase4_rq2_intelligence_production_model_review.xlsx',infer_file_role('rq2_pathway_typology.xlsx')['action'])
 def test_rq3_guide_unchanged(self):self.assertIn('phase4_rq3_field_evolution_map_review.xlsx',infer_file_role('rq3_temporal_evolution_matrix.xlsx')['action'])
if __name__=='__main__':unittest.main()
