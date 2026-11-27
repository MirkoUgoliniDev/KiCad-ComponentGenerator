"""@brief The STEP text a faked FreeCAD child writes, shaped like a real export.

Every test that plays `freecadcmd` with a Python child (or a replaced
`run_logged`) writes this text as the exported model, so the whole success
path of `step_generator._launch_freecad` runs on it as on a real file: the
trailer check, the colours (`colorize_step`) and the identity
(`label_step_file`). A stand-in with an empty header used to pass the first
two and be refused by the third, adding a warning to runs the tests call
clean.

The shape is the one FreeCAD 1.x / OpenCASCADE 7.8 writes with `Import.export`
(read from generated/*/*.3dshapes/*.step): the header wrapped over two lines,
a root product named after the FreeCAD document and one product per piece,
placed in the root by a NEXT_ASSEMBLY_USAGE_OCCURRENCE. The geometry is
reduced to what the program reads: one MANIFOLD_SOLID_BREP per piece and the
geometric context.
"""

#: Header of a FreeCAD export, with FreeCAD's own defaults in every field.
FREECAD_HEADER = (
    "ISO-10303-21;\nHEADER;\n"
    "FILE_DESCRIPTION(('FreeCAD Model'),'2;1');\n"
    "FILE_NAME('Open CASCADE Shape Model','2026-11-18T18:29:18',('Author'),(\n"
    "    ''),'Open CASCADE STEP processor 7.8','FreeCAD','Unknown');\n"
    "FILE_SCHEMA(('AUTOMOTIVE_DESIGN { 1 0 10303 214 1 1 1 1 }'));\n"
    "ENDSEC;\nDATA;\n"
)

#: Name FreeCAD gives the root product: the document's (`freecad_build_body`).
FREECAD_ROOT = "kicadgen_body"


def _product_chain(first, name):
    """@brief The entities OpenCASCADE writes for one product, ids from `first`.

    @param first Id of the SHAPE_DEFINITION_REPRESENTATION; the product
        definition is ``first + 2``, the product ``first + 4``.
    @param name Product id and name.
    @return The seven lines, in the order of a real file.
    """
    return (
        f"#{first} = SHAPE_DEFINITION_REPRESENTATION(#{first + 1},#{first + 7});\n"
        f"#{first + 1} = PRODUCT_DEFINITION_SHAPE('','',#{first + 2});\n"
        f"#{first + 2} = PRODUCT_DEFINITION('design','',#{first + 3},#{first + 6});\n"
        f"#{first + 3} = PRODUCT_DEFINITION_FORMATION('','',#{first + 4});\n"
        f"#{first + 4} = PRODUCT('{name}','{name}','',(#{first + 5}));\n"
        f"#{first + 5} = PRODUCT_CONTEXT('',#2,'mechanical');\n"
        f"#{first + 6} = PRODUCT_DEFINITION_CONTEXT('part definition',#2,'design');\n"
    )


def freecad_step(root=FREECAD_ROOT, pieces=("Body",)):
    """@brief A complete STEP as the FreeCAD child exports it.

    @param root Name of the root product (the FreeCAD document name).
    @param pieces Names of the pieces placed in the root, one solid each, in
        export order: `colorize_step` needs one colour per piece.
    @return The text, LF line ends, closed by the ISO 10303-21 trailer.
    """
    lines = [
        FREECAD_HEADER,
        "#1 = APPLICATION_PROTOCOL_DEFINITION('international standard',\n"
        "  'automotive_design',2000,#2);\n"
        "#2 = APPLICATION_CONTEXT(\n"
        "  'core data for automotive mechanical design processes');\n",
        _product_chain(3, root),
        "#10 = SHAPE_REPRESENTATION('',(#11),#12);\n"
        "#11 = AXIS2_PLACEMENT_3D('',#13,#14,#15);\n"
        "#12 = ( GEOMETRIC_REPRESENTATION_CONTEXT(3)\n"
        "GLOBAL_UNCERTAINTY_ASSIGNED_CONTEXT((#16)) GLOBAL_UNIT_ASSIGNED_CONTEXT(\n"
        "(#17,#18,#19)) REPRESENTATION_CONTEXT('Context #1',\n"
        "  '3D Context with UNIT and UNCERTAINTY') );\n",
    ]
    for index, piece in enumerate(pieces):
        first = 100 * (index + 1)
        lines.append(_product_chain(first, piece))
        lines.append(
            f"#{first + 7} = ADVANCED_BREP_SHAPE_REPRESENTATION('',(#11,#{first + 8}),#12);\n"
            f"#{first + 8} = MANIFOLD_SOLID_BREP('',#{first + 9});\n"
            f"#{first + 9} = CLOSED_SHELL('',());\n"
            f"#{first + 10} = NEXT_ASSEMBLY_USAGE_OCCURRENCE('{index + 1}','{piece}','',#5,"
            f"#{first + 2},$);\n")
    lines.append("ENDSEC;\nEND-ISO-10303-21;\n")
    return "".join(lines)


#: The model of a one-piece component: what most faked children write.
FREECAD_STEP = freecad_step()


def product_names(step_text):
    """@brief (id, name) literals of every PRODUCT of a STEP text, in file order.

    @param step_text STEP text, or the decoded content of a STEP file.
    @return The two string literals of each product, quotes included.
    """
    import re
    return re.findall(r"= PRODUCT\(\s*('(?:[^']|'')*')\s*,\s*('(?:[^']|'')*')\s*,", step_text)
