import unittest

from codeos2.relay import INPUT_CAP, MODEL, OUTPUT_CAP, REQUEST_CAP, completion_charge, cost


class RelayPricingTests(unittest.TestCase):
    def test_reservation_covers_maximum_standard_usage(self):
        self.assertEqual(cost(INPUT_CAP, 0, OUTPUT_CAP), 370551)
        self.assertLessEqual(cost(INPUT_CAP, 0, OUTPUT_CAP), REQUEST_CAP)

    def test_reconciles_only_matching_completed_usage(self):
        response = {
            "status": "completed", "model": MODEL, "service_tier": "default",
            "usage": {"input_tokens": 1000, "output_tokens": 100,
                      "input_tokens_details": {"cached_tokens": 500}},
        }
        self.assertEqual(completion_charge(response, OUTPUT_CAP), 949)
        for override in ({"status": "incomplete"}, {"service_tier": "priority"}, {"usage": {}},
                         {"usage": {"input_tokens": INPUT_CAP + 1, "output_tokens": 10}}):
            self.assertIsNone(completion_charge({**response, **override}, OUTPUT_CAP))
