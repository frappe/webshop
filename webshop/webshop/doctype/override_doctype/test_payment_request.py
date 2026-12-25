# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt
import unittest
from unittest.mock import patch

import frappe
from erpnext.accounts.doctype.payment_request.payment_request import make_payment_request
from erpnext.accounts.doctype.sales_invoice.test_sales_invoice import create_sales_invoice
from frappe.utils import get_url

BUYER = "test_webshop_payer@example.com"
GATEWAY = "_Test Webshop Payment Gateway"


class TestPaymentAuthorized(unittest.TestCase):
	def setUp(self):
		self.addCleanup(frappe.clear_document_cache, "Webshop Settings", "Webshop Settings")
		self.addCleanup(frappe.db.rollback)
		self.addCleanup(frappe.set_user, "Administrator")
		frappe.set_user("Administrator")

		if not frappe.db.exists("User", BUYER):
			frappe.get_doc(
				{"doctype": "User", "email": BUYER, "first_name": "Payer", "send_welcome_email": 0}
			).insert()

		frappe.get_doc(
			{
				"doctype": "Payment Gateway",
				"gateway": GATEWAY,
				"payment_gateway_account": [
					{"company": "_Test Company", "payment_account": "_Test Bank - _TC", "is_default": 1}
				],
			}
		).insert()
		controller = patch(
			"erpnext.accounts.doctype.payment_request.payment_request._get_payment_gateway_controller"
		)
		controller.start().return_value.get_payment_url.return_value = "https://example.com/pay"
		self.addCleanup(controller.stop)

		set_webshop_settings(enabled=1, payment_success_url="Invoices")
		self.invoice = create_sales_invoice()
		self.payment_request = make_payment_request(
			dt="Sales Invoice",
			dn=self.invoice.name,
			recipient_id=BUYER,
			mute_email=1,
			submit_doc=1,
			return_doc=1,
			payment_gateway=GATEWAY,
			payment_account="_Test Bank - _TC",
		)

	def test_payment_confirmed_by_a_guest_is_booked(self):
		self.assertIsNone(self.confirm("Guest"))
		self.assert_booked_once()

	def test_payment_is_booked_when_the_webshop_is_disabled(self):
		set_webshop_settings(enabled=0)

		self.assertIsNone(self.confirm(BUYER))
		self.assert_booked_once()

	def test_second_confirmation_books_nothing(self):
		self.confirm("Guest")

		self.assertEqual(self.confirm(BUYER), "/invoices")
		self.assert_booked_once()

	def test_buyer_is_sent_to_the_chosen_page(self):
		self.assertEqual(self.confirm(BUYER), "/invoices")
		self.assert_booked_once()

		set_webshop_settings(payment_success_url="")
		self.assertEqual(self.confirm(BUYER), get_url(f"/orders/{self.invoice.name}"))

	def test_pending_payment_is_not_booked(self):
		self.assertIsNone(self.confirm(BUYER, "Pending"))
		self.assertEqual(self.get_payment_entries(), [])

	def confirm(self, user, status="Completed"):
		"""Report the payment the way a payment gateway does."""
		frappe.set_user(user)
		try:
			return frappe.get_doc("Payment Request", self.payment_request.name).run_method(
				"on_payment_authorized", status
			)
		finally:
			frappe.set_user("Administrator")

	def assert_booked_once(self):
		self.assertEqual(len(self.get_payment_entries()), 1)
		self.assertEqual(frappe.db.get_value("Payment Request", self.payment_request.name, "status"), "Paid")
		self.assertEqual(frappe.db.get_value("Sales Invoice", self.invoice.name, "outstanding_amount"), 0)

	def get_payment_entries(self):
		return frappe.get_all(
			"Payment Entry Reference",
			filters={"reference_name": self.invoice.name, "docstatus": 1},
			pluck="parent",
		)


def set_webshop_settings(**values):
	frappe.db.set_single_value("Webshop Settings", values)
	frappe.clear_document_cache("Webshop Settings", "Webshop Settings")
