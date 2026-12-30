"""Regression checks for the converter's annotation, audit and role labels."""
import tempfile
import unittest
from pathlib import Path

from lxml import etree

from convert import audit_ana, conllu2tei, government
from convert.common import TEI_NS, XML_ID


class AnnotationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name) / "sample.xml"
        ann = Path(tmp.name) / "sample.ana.xml"
        conllu = Path(tmp.name) / "sample.conllu"
        base.write_text(f"""<TEI xmlns="{TEI_NS}" xml:id="sample">
            <teiHeader><fileDesc><titleStmt/></fileDesc></teiHeader>
            <text><body><u xml:id="sample.u1" who="#p1">
            <seg xml:id="sample.seg1">Vado al Foro.</seg>
            <seg xml:id="sample.seg2">sua illustre!</seg>
            </u></body></text></TEI>""", encoding="utf-8")
        conllu.write_text(
            "# newpar id = sample.ana.seg1\n# sent_id = sample.ana.seg1.1\n"
            "1\tVado\tandare\tVERB\tV\t_\t0\troot\t_\t_\n"
            "2-3\tal\t_\t_\t_\t_\t_\t_\t_\t_\n"
            "2\ta\ta\tADP\tE\t_\t4\tcase\t_\t_\n"
            "3\til\til\tDET\tRD\t_\t4\tdet\t_\t_\n"
            "4\tForo\tForo\tPROPN\tSP\t_\t1\tobl\t_\tNER=B-LOC|SpaceAfter=No\n"
            "5\t.\t.\tPUNCT\tFS\t_\t1\tpunct\t_\t_\n\n"
            "# newpar id = sample.ana.seg2\n# sent_id = sample.ana.seg2.1\n"
            "1\tsua illustre\tillustre\tADJ\tA\t_\t0\troot\t_\tSpaceAfter=No\n"
            "2\t!\t!\tPUNCT\tFS\t_\t1\tpunct\t_\t_\n\n", encoding="utf-8")
        self.paths = (str(base), str(ann))
        self.counts = conllu2tei.build_component(str(base), str(conllu), str(ann))
        self.tree = etree.parse(str(ann))

    def problems(self):
        self.tree.write(self.paths[1], encoding="utf-8")
        return audit_ana.check(self.paths)[1]

    def test_roundtrip(self):
        self.assertEqual(self.counts["s"], 2)
        self.assertEqual(self.counts["name"], 1)
        self.assertEqual(self.counts["link"], 7)
        self.assertFalse(audit_ana.check(self.paths)[1])
        ids = [e.get(XML_ID) for e in self.tree.iter(audit_ana.S, audit_ana.W, audit_ana.PC)]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertIn("sample.ana.seg1.1.2-3", ids)
        self.assertIn("sample.ana.seg2.1.1.1", ids)
        self.assertNotIn(None, ids)

    def test_disappearing_id_is_fatal(self):
        del next(self.tree.iter(audit_ana.W)).attrib[XML_ID]
        with self.assertRaisesRegex(RuntimeError, "without xml:id"):
            conllu2tei.assert_ids(self.tree.getroot(), self.paths[1])
        self.assertIn("missing-id", self.problems())

    def test_cross_sentence_dependency(self):
        link = next(self.tree.iter(audit_ana.LINK))
        link.set("target", "#sample.ana.seg2.1.1 #sample.ana.seg1.1.1")
        self.assertIn("link-unresolved", self.problems())

    def test_reordered_segments_and_speaker(self):
        u = next(self.tree.iter(audit_ana.U))
        u.set("who", "#p2")
        u.append(u[0])
        errors = self.problems()
        self.assertIn("turn-or-speaker", errors)
        self.assertIn("seg-id-or-order", errors)

    def test_text_mismatch(self):
        next(self.tree.iter(audit_ana.W)).text = "Andiamo"
        self.assertIn("text-differs", self.problems())

    def test_lemma_whitespace_does_not_change_surface_form(self):
        tok = conllu2tei.Tok("1", "vita e", words=[
            ("1", "vita e", "vita ", "NOUN", "S", "_", "0", "root"),
        ])
        sentence = conllu2tei.sentence_el(conllu2tei.Sent("s1", [tok]))
        self.assertEqual(audit_ana.seg_text(sentence), "vita e")
        for word in sentence.iter(audit_ana.W):
            self.assertEqual(word.get("lemma"), "vita")
        self.assertEqual(conllu2tei._lemma(" di fronte "), "di fronte")
        self.assertIsNone(conllu2tei._lemma(" "))

    def test_invalid_multiword_range(self):
        tok = conllu2tei.Tok("1-2", "ed ai", words=[
            ("1", "ed", "e", "CCONJ", "CC", "_", "0", "root"),
            ("2", "a", "a", "ADP", "E", "_", "1", "case"),
        ])
        with self.assertRaisesRegex(RuntimeError, "at least 2 remaining words, got 1"):
            conllu2tei.sentence_el(conllu2tei.Sent("s1", [tok]))


class TranslationTests(unittest.TestCase):
    def test_historical_and_republican_forms(self):
        examples = {
            "Ministro della Marina Mercantile": "Minister for the Merchant Navy",
            "Vicepresidente del Consiglio": "Vice President of the Council of Ministers",
            "Viceministro dell'Economia e delle finanze": "Deputy Minister for the Economy and Finance",
            "Sottosegretario di Stato alla Sanita'": "Undersecretary of State for Health",
            "Ministro senza portafoglio per le pari opportunità": "Minister without Portfolio for Equal Opportunities",
            "Ministro di un dicastero sconosciuto": None,
        }
        for label, english in examples.items():
            with self.subTest(label=label):
                self.assertEqual(government.office_en(label), english)


if __name__ == "__main__":
    unittest.main()
