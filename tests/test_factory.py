import unittest

from factory import Factory, Line, MaterialOrder, plan, quarter_index


class FactoryTests(unittest.TestCase):
    def test_material_lead_time_crosses_year(self):
        self.assertEqual(MaterialOrder("R1", 2, (1, 4)).arrival, (2, 1))
        self.assertEqual(MaterialOrder("R3", 2, (1, 4)).arrival, (2, 2))
        self.assertEqual(quarter_index((2, 1)), 5)

    def test_work_in_process_survives_separate_year_calls(self):
        factory = Factory([Line("manual", "P2", True, production_seasons=2)],
                          material_stock={"R2": 1, "R3": 1})
        first = factory.schedule({(1, 4): {"manual": "P2"}}, (1, 4))
        self.assertEqual(first["wip"], {"P2": 1})
        second = factory.schedule({}, (2, 2))
        self.assertEqual(second["history"][-1]["completed"], {"P2": 1})
        self.assertEqual(second["wip"], {})

    def test_inventory_is_shared_between_lines_and_products(self):
        # 一条线生产 P2，下一季可被 P5 的二次加工直接消耗。
        lines = [Line("p2", "P2", True), Line("p5", "P2", True)]
        result = plan(lines, {(1, 1): {"p2": "P2"}, (1, 2): {"p5": "P5"}},
                      horizon=(1, 2), initial_material={"R2": 4, "R3": 1, "R4": 1})
        self.assertEqual(result["history"][0]["wip"], {"P2": 1})
        self.assertEqual(result["history"][1]["completed"], {"P2": 1})
        self.assertEqual(result["wip"], {"P5": 1})
        self.assertEqual(result["product_stock"].get("P2", 0), 0)
        self.assertEqual(result["wip"].get("P2", 0), 0)

    def test_flexible_line_can_retarget_but_fixed_line_cannot(self):
        flex = Line("flex", "P2", True)
        fixed = Line("fixed", "P2", False)
        result = plan([flex, fixed], {(1, 1): {"flex": "P3", "fixed": "P3"}},
                      horizon=(1, 1), initial_material={"R1": 1, "R3": 2, "R4": 1})
        self.assertEqual(result["history"][0]["wip"], {"P3": 1})

    def test_emergency_purchase_charges_only_incremental_loss(self):
        result = plan([Line("a", "P2", True)], {(1, 1): {"a": "P2"}},
                      horizon=(1, 1), emergency=True)
        self.assertEqual(result["emergency_spend"], 40)
        self.assertEqual(result["emergency_loss"], 20)

    def test_cross_year_delivery_with_emergency_purchase(self):
        result = plan([Line("a", "P2", True)], {(1, 4): {"a": "P2"}},
                      horizon=(2, 1), emergency=True, initial_material={"R2": 1},
                      deliveries={(2, 1): {"P2": 1}})
        self.assertEqual(result["history"][-1]["delivered"], {"P2": 1})
        self.assertEqual(result["product_stock"]["P2"], 0)
        self.assertEqual(result["emergency_loss"], 10)
        self.assertFalse(result["rejected"])


if __name__ == "__main__":
    unittest.main()
