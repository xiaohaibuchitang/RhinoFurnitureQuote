import copy,unittest
import FurnitureQuoteCore as core
from test_thickness import fixture,board

class RuntimePerfTests(unittest.TestCase):
    def test_prepared_and_public_api_identical(self):
        lib=core.normalize_library(fixture());rows=[board('A',12),board('B',15)]
        a=core.calculate_quote(rows,lib,3)
        b=core.calculate_quote(rows,lib,3,prepared_library=True)
        self.assertEqual(a,b)
    def test_prepared_calculation_does_not_mutate_library(self):
        lib=core.normalize_library(fixture());before=copy.deepcopy(lib)
        core.calculate_quote([board('A',12)],lib,2,prepared_library=True)
        self.assertEqual(lib,before)
    def test_normalizer_preserves_source_library(self):
        lib=fixture();before=copy.deepcopy(lib);result=core.normalize_library(lib)
        self.assertEqual(lib,before);self.assertIsNot(result,lib)
