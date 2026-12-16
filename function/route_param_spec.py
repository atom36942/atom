# import

# function
# Atom's route param specs shared by several routers (func_request_param_read): a router imports one (from function.route_param_spec import OBJECT_READ) and adds its own as OBJECT_READ + [{...}],
# so a paging or filter param is written once for every tier. Plain values only: the OpenAPI spec reads them from the route's module.
PAGE = [{"name": "after", "type": "str"}, {"name": "page", "type": "int", "minimum": 1}]
OBJECT_READ = [{"name": "table", "type": "str", "required": True}, *PAGE, {"name": "order", "type": "str", "default": "id desc"}, {"name": "column", "type": "str", "default": "*"}, {"name": "relation", "type": "list", "default": []}, {"name": "filter", "type": "list", "default": []}, {"name": "group_column", "type": "str"}, {"name": "group_values", "type": "list"}]
OBJECT_READ_EXPORT = [{"name": "table", "type": "str", "required": True}, {"name": "order", "type": "str", "default": "id desc"}, {"name": "column", "type": "str", "default": "*"}, {"name": "filter", "type": "list", "default": []}, {"name": "limit", "type": "int"}, {"name": "label", "type": "bool", "default": False}, {"name": "relation", "type": "list", "default": []}]
TABLE_COLUMN_GROUPBY = [{"name": "table", "type": "str", "required": True}, {"name": "column", "type": "list", "required": True}, {"name": "agg", "type": "str", "allowed": ["count", "sum", "avg", "min", "max"], "default": "count"}, {"name": "agg_column", "type": "str", "default": "*"}, {"name": "limit", "type": "int", "default": 1000}, *PAGE, {"name": "order", "type": "str", "default": "count desc"}, {"name": "filter", "type": "list", "default": []}]
TABLE_COLUMN_DISTINCT = [{"name": "table", "type": "str", "required": True}, {"name": "column", "type": "str", "required": True}, {"name": "limit", "type": "int", "default": 1000}, *PAGE, {"name": "order", "type": "str", "allowed": ["item asc", "item desc", "asc", "desc"], "default": "item asc"}, {"name": "filter", "type": "list", "default": []}]
