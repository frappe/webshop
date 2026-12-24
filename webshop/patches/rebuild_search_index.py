from webshop.webshop.redisearch_utils import create_website_items_index


def execute():
	"Rebuild once: the index may lack items lost on clear cache, or still have unpublished ones."
	create_website_items_index()
