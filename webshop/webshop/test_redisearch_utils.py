# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt
import unittest
from unittest.mock import MagicMock, patch

import frappe
from erpnext.stock.doctype.item.test_item import make_item
from redis import ResponseError

from webshop.templates.pages.product_search import get_category_suggestions, product_search
from webshop.webshop import redisearch_utils
from webshop.webshop.doctype.website_item.website_item import make_website_item
from webshop.webshop.doctype.wishlist.wishlist import add_to_wishlist
from webshop.webshop.redisearch_utils import (
	INDEX_REBUILD_JOB,
	WEBSITE_ITEM_INDEX,
	WEBSITE_ITEM_KEY_PREFIX,
	WEBSITE_ITEM_NAME_AUTOCOMPLETE,
	create_website_items_index,
	get_cache_key,
	is_search_module_loaded,
	make_key,
)

SETTINGS = "webshop.webshop.doctype.webshop_settings.webshop_settings"
REBUILD_METHOD = "webshop.webshop.redisearch_utils.create_website_items_index"


def make_search_item(name, **values):
	item = make_item(name, {"item_group": "_Test Item Group"})
	web_item = frappe.db.exists("Website Item", {"item_code": item.name}) or make_website_item(item)[0]
	web_item = frappe.get_doc("Website Item", web_item)
	web_item.update({"published": 1, **values})
	web_item.save()
	return web_item


class TestRedisearchUtils(unittest.TestCase):
	"""Runs without the search module, its commands are mocked."""

	def setUp(self):
		self.web_item = make_search_item("_Test Search Kettle")
		self.index = MagicMock()
		self.index.info.return_value = {"num_docs": "1"}

		for target in (redisearch_utils, frappe.get_module("webshop.templates.pages.product_search")):
			self.start(patch.object(target, "is_redisearch_enabled", return_value=True))
		self.start(patch.object(frappe.cache, "ft", return_value=self.index))
		self.enqueue = self.start(patch("frappe.enqueue"))
		frappe.cache.delete_value(INDEX_REBUILD_JOB)

	def tearDown(self):
		frappe.db.rollback()
		frappe.cache.delete_keys(WEBSITE_ITEM_KEY_PREFIX)
		frappe.cache.delete_value(INDEX_REBUILD_JOB)

	def start(self, patcher):
		self.addCleanup(patcher.stop)
		return patcher.start()

	def is_in_cache(self, web_item):
		return bool(frappe.cache.exists(get_cache_key(web_item.name)))

	def test_index_is_created_when_redisearch_gets_enabled(self):
		frappe.db.set_single_value(
			"Webshop Settings", {"is_redisearch_enabled": 0, "search_index_fields": "item_code"}
		)

		with patch(f"{SETTINGS}.create_website_items_index") as create_index:
			settings = frappe.get_doc("Webshop Settings")
			settings.is_redisearch_enabled = 1
			settings.save()
			create_index.assert_called_once()

			settings.save()
			create_index.assert_called_once()

	def test_missing_index_falls_back_to_db_and_queues_one_rebuild(self):
		self.index.search.side_effect = self.index.info.side_effect = ResponseError("no such index")

		for _i in range(2):
			result = product_search("Search Kettle")
			self.assertFalse(result["from_redisearch"])
			self.assertIn(self.web_item.web_item_name, [d.web_item_name for d in result["results"]])

		self.enqueue.assert_called_once()
		self.assertEqual(self.enqueue.call_args.args[0], REBUILD_METHOD)

	def test_empty_index_falls_back_to_db(self):
		self.index.search.return_value.docs = []

		self.assertEqual(product_search("Search Kettle"), {"from_redisearch": True, "results": []})
		self.enqueue.assert_not_called()

		self.index.info.return_value = {"num_docs": "0"}
		self.assertTrue(product_search("Search Kettle")["results"])
		self.enqueue.assert_called_once()

	def test_failed_search_does_not_rebuild_a_good_index(self):
		self.index.search.side_effect = ResponseError("Syntax error")

		with patch("frappe.log_error") as log_error:
			self.assertTrue(product_search("Search Kettle")["results"])

		log_error.assert_called_once()
		self.enqueue.assert_not_called()

	def test_query_without_letters_or_digits(self):
		self.assertEqual(product_search("%")["results"], [])
		self.index.search.assert_not_called()

	def test_missing_category_suggestions_fall_back_to_db(self):
		frappe.db.set_value("Item Group", "_Test Item Group", "show_in_website", 1)
		self.index.sugget.return_value = []
		self.index.suglen.return_value = 0

		categories = get_category_suggestions("_Test Item Group")["results"]
		self.assertIn("_Test Item Group", [d.name for d in categories])

	def test_unpublished_item_is_removed_from_index(self):
		self.web_item.save()
		self.assertTrue(self.is_in_cache(self.web_item))

		self.web_item.published = 0
		self.web_item.save()
		self.assertFalse(self.is_in_cache(self.web_item))

	def test_deleted_item_is_removed_from_index(self):
		self.web_item.save()
		self.web_item.delete()

		self.assertFalse(self.is_in_cache(self.web_item))
		self.index.sugdel.assert_called_once_with(WEBSITE_ITEM_NAME_AUTOCOMPLETE, self.web_item.web_item_name)

	def test_item_stays_in_index_when_delete_is_refused(self):
		self.web_item.save()
		add_to_wishlist(self.web_item.item_code)

		self.assertRaises(frappe.LinkExistsError, self.web_item.delete)
		self.assertTrue(self.is_in_cache(self.web_item))

	def test_suggestion_is_kept_while_another_item_has_the_name(self):
		make_search_item("_Test Search Kettle 2", web_item_name=self.web_item.web_item_name)
		self.web_item.delete()

		self.index.sugdel.assert_not_called()

	def test_clear_cache_keeps_indexed_items(self):
		self.web_item.save()
		frappe.clear_cache()

		self.assertTrue(self.is_in_cache(self.web_item))


class TestRedisearch(unittest.TestCase):
	"""Runs against the search module, skipped where redis does not have it."""

	def setUp(self):
		if not is_search_module_loaded():
			self.skipTest("Redis has no search module")

		self.web_item = make_search_item("_Test Search Kettle")
		frappe.db.set_single_value("Webshop Settings", "is_redisearch_enabled", 1)
		create_website_items_index()

	def tearDown(self):
		frappe.db.rollback()

		if is_search_module_loaded():
			# leave the index as the database has it
			frappe.cache.delete_keys(WEBSITE_ITEM_KEY_PREFIX)
			create_website_items_index()

	def search(self):
		result = product_search("Search Kettle")
		return result["from_redisearch"], [d["web_item_name"] for d in result["results"]]

	def test_search_survives_clear_cache(self):
		frappe.clear_cache()
		self.assertEqual(self.search(), (True, [self.web_item.web_item_name]))

	def test_lost_index_is_rebuilt(self):
		frappe.cache.delete_value(INDEX_REBUILD_JOB)
		frappe.cache.ft(WEBSITE_ITEM_INDEX).dropindex(delete_documents=True)

		with patch("frappe.enqueue") as enqueue:
			self.assertEqual(self.search(), (False, [self.web_item.web_item_name]))

		frappe.get_attr(enqueue.call_args.args[0])()
		self.assertEqual(self.search(), (True, [self.web_item.web_item_name]))

	def test_rebuild_drops_items_that_are_no_longer_published(self):
		frappe.db.set_value("Website Item", self.web_item.name, "published", 0)
		create_website_items_index()

		self.assertEqual(self.search()[1], [])

	def test_deleted_item_is_not_found(self):
		self.web_item.delete()
		self.assertEqual(self.search()[1], [])
