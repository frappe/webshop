# Copyright (c) 2021, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

import json

import frappe
from frappe.utils import cint, cstr
from redis import ResponseError
from redis.commands.search.query import Query

from webshop.webshop.doctype.override_doctype.item_group import get_item_for_list_in_html
from webshop.webshop.redisearch_utils import (
	WEBSITE_ITEM_CATEGORY_AUTOCOMPLETE,
	WEBSITE_ITEM_INDEX,
	WEBSITE_ITEM_NAME_AUTOCOMPLETE,
	is_index_empty,
	is_redisearch_enabled,
	queue_index_rebuild,
)
from webshop.webshop.shopping_cart.product_info import set_product_info_for_website

no_cache = 1


def get_context(context):
	context.show_search = True


@frappe.whitelist(allow_guest=True)
def get_product_list(search=None, start=0, limit=12):
	data = get_product_data(search, start, limit)

	for item in data:
		set_product_info_for_website(item)

	return [get_item_for_list_in_html(r) for r in data]


def get_product_data(search=None, start=0, limit=12):
	# limit = 12 because we show 12 items in the grid view
	# base query
	query = """
		SELECT
			web_item_name, item_name, item_code, brand, route,
			website_image, thumbnail, item_group,
			description, web_long_description as website_description,
			website_warehouse, ranking
		FROM `tabWebsite Item`
		WHERE published = 1
		"""

	# search term condition
	if search:
		query += """ and (item_name like %(search)s
				or web_item_name like %(search)s
				or brand like %(search)s
				or web_long_description like %(search)s)"""
		search = "%" + cstr(search) + "%"

	# order by
	query += """ ORDER BY ranking desc, modified desc limit %s offset %s""" % (
		cint(limit),
		cint(start),
	)

	return frappe.db.sql(query, {"search": search}, as_dict=1)  # nosemgrep


@frappe.whitelist(allow_guest=True)
def search(query):
	product_results = product_search(query)
	category_results = get_category_suggestions(query)

	return {
		"product_results": product_results.get("results") or [],
		"category_results": category_results.get("results") or [],
	}


@frappe.whitelist(allow_guest=True)
def product_search(query, limit=10, fuzzy_search=True):
	search_results = {"from_redisearch": True, "results": []}

	if not is_redisearch_enabled():
		# Redisearch module not enabled
		search_results["from_redisearch"] = False
		search_results["results"] = get_product_data(query, 0, limit)
		return search_results

	if not query or not clean_up_query(query).strip():
		return search_results

	results = search_index(query, limit, fuzzy_search)
	if results is None:
		# The index can't answer, query db
		search_results["from_redisearch"] = False
		search_results["results"] = get_product_data(query, 0, limit)
		return search_results

	search_results["results"] = sorted(results, key=lambda k: frappe.utils.cint(k["ranking"]), reverse=True)

	return search_results


def search_index(query, limit, fuzzy_search):
	"Return the matching items, or None if the index is lost or fails."
	results = None

	try:
		results = get_products_from_index(clean_up_query(query), limit, fuzzy_search)
	except ResponseError:
		if not is_index_empty():
			frappe.log_error("Redisearch Error", defer_insert=True)
			return

	if not results and is_index_empty():
		queue_index_rebuild()
		return

	return results


def get_products_from_index(query, limit, fuzzy_search):
	redis = frappe.cache()

	# TODO: Check perf/correctness with Suggestions & Query vs only Query
	# TODO: Use Levenshtein Distance in Query (max=3)
	redisearch = redis.ft(WEBSITE_ITEM_INDEX)
	suggestions = redisearch.sugget(
		WEBSITE_ITEM_NAME_AUTOCOMPLETE,
		query,
		num=limit,
		fuzzy=fuzzy_search and len(query) > 3,
	)

	# Build a query
	query_string = query

	for s in suggestions:
		query_string += f"|('{clean_up_query(s.string)}')"

	q = Query(query_string)
	results = redisearch.search(q)

	return [convert_to_dict(d) for d in results.docs]


def clean_up_query(query):
	return "".join(c for c in query if c.isalnum() or c.isspace())


def convert_to_dict(redis_search_doc):
	return redis_search_doc.__dict__


@frappe.whitelist(allow_guest=True)
def get_category_suggestions(query):
	search_results = {"results": []}

	if not is_redisearch_enabled():
		# Redisearch module not enabled, query db
		search_results["results"] = get_categories_from_db(query)
		return search_results

	if not query:
		return search_results

	ac = frappe.cache().ft()
	suggestions = ac.sugget(WEBSITE_ITEM_CATEGORY_AUTOCOMPLETE, query, num=10, with_payloads=True)

	if not suggestions and not ac.suglen(WEBSITE_ITEM_CATEGORY_AUTOCOMPLETE):
		# The suggestions are lost, query db
		search_results["results"] = get_categories_from_db(query)
		return search_results

	results = [json.loads(s.payload) for s in suggestions]

	search_results["results"] = results

	return search_results


def get_categories_from_db(query):
	return frappe.db.get_all(
		"Item Group",
		filters={"name": ["like", "%{0}%".format(query)], "show_in_website": 1},
		fields=["name", "route"],
	)
