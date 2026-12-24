import unittest
import json
import pathlib
from pydantic import BaseModel, Field
from typing import Optional, List
import yaml

from datalineage.lineage import lineage
from datalineage.util import safe_read
from datalineage.renderer.mermaid_renderer import MermaidRenderer


class ConfigurationModel(BaseModel):
    path: str = Field(description="Path from pwd")
    input_path: str = Field(description="input path")
    output_path: str = Field(description="output path")
    schema_path: str = Field(description="path to schema json file.")
    dialect: Optional[str] = Field(description="sqlglot dialect", default=None)

    # TODO: allow output_type to be mermaid
    output_type: str = Field(
        description="renderer type. Available options is json and mermaid, default to json",
        default="json",
    )


"""Test lineage with configuration, defined in the lineage_conf.yaml file.
"""


class TestLineage(unittest.TestCase):
    PWD = pathlib.Path(__file__).parent.resolve()
    CONF_PATH = PWD / "lineage_conf.yaml"

    def setUp(self) -> None:
        super().setUp()

        self.configurations: List[ConfigurationModel] = []

        with self.subTest("test load configuration from path"):
            data = safe_read(str(self.CONF_PATH))
            self.assertIsNotNone(data)

            conf: List = yaml.safe_load(data or "")
            self.assertIsInstance(conf, list)
            self.assertTrue(len(conf) > 0)

            self.configurations = list(map(ConfigurationModel.model_validate, conf))

    def validate_lineage_equal(
        self,
        test_name: str,
        sql: str,
        dialect: Optional[str],
        schema: Optional[dict],
        output_str: str,
        output_type: str,
    ):
        self.assertTrue(
            output_type in {"json", "mermaid"},
            "output type must be json or mermaid, currently: {}".format(output_type),
        )

        with self.subTest("Test lineage equal: {}".format(test_name)):
            generated_lineage = lineage(sql, dialect, schema)
            if output_type == "json":
                self.assertEqual(json.dumps(generated_lineage.to_json_dict(), indent=4), output_str)
            elif output_type == "mermaid":
                self.assertEqual(MermaidRenderer().render(generated_lineage), output_str)
            else:
                raise ValueError("Unsupported output_type, currently: {}".format(output_type))

            another_generated_lineage = lineage(sql, dialect, schema)
            self.assertEqual(
                generated_lineage,
                another_generated_lineage,
                "FLAKY: lineage generates inconsistent results!",
            )

    def test_lineage(self):
        print("test lineage")
        for conf in self.configurations:
            path = self.PWD / conf.path
            input_str = safe_read(str(path / conf.input_path))
            output_str = safe_read(str(path / conf.output_path))
            schema_str = safe_read(str(path / conf.schema_path))
            self.assertIsNotNone(
                input_str, "input sql should not be None, path: {}".format(path / conf.input_path)
            )
            self.assertIsNotNone(
                output_str, "output should not be None, path: {}".format(path / conf.output_path)
            )
            self.assertIsNotNone(
                schema_str, "schema should not be None, path: {}".format(path / conf.schema_path)
            )
            schema = json.loads(schema_str or "")

            self.validate_lineage_equal(
                test_name=f"{pathlib.Path(conf.path) / conf.input_path} -> {pathlib.Path(conf.path) / conf.output_path}",
                sql=input_str or "",
                dialect=conf.dialect,
                schema=schema,
                output_str=output_str or "",
                output_type=conf.output_type,
            )

    def test_merge_update_plain_table_source(self):
        # Regression test for #40: with a plain-table USING source, the
        # WHEN MATCHED THEN UPDATE SET columns referencing the source
        # (d.name, d.phone) must link to the destination columns, while
        # destination-side references (c.state) must not.
        sql = """
        merge into catalog.schema1.customer_metric c
        using catalog.schema1.customer d
        on c.name = d.name
        when matched then update set state = COALESCE(c.state, d.name), phone = d.phone
        when not matched then insert
        values(d.name, d.phone, d.address, 'no state', 'unknown')
        """
        schema_path = self.PWD / "test_cases" / "test_merge" / "schema.json"
        schema = json.loads(safe_read(str(schema_path)) or "")

        root = lineage(sql, None, schema)

        # Column-level edges: (source table, source column) ->
        # (destination table, destination column). A column node records
        # its sources as downstreams, so invert while walking.
        column_edges = set()
        for node in root.walk():
            for child in node.children:
                for source in child.downstreams:
                    column_edges.add((str(node.name), child.name, str(source.name)))

        # destination table name is the qualified table expression
        state_sources = {
            source_col
            for table, dest_col, source_col in column_edges
            if "customer_metric" in table and dest_col == "state"
        }
        phone_sources = {
            source_col
            for table, dest_col, source_col in column_edges
            if "customer_metric" in table and dest_col == "phone"
        }
        self.assertIn("name", state_sources)
        self.assertIn("phone", phone_sources)
        # c.state is destination-side and must not become a source of state
        self.assertNotIn("state", state_sources)


if __name__ == "__main__":
    unittest.main()
