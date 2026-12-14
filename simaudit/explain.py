"""Plain-language explanations for each check: why it matters, what a reviewer
should do, a hint for students, and a reflection question.

In step 3 the LLM agent will write case-specific explanations; these templates
are the fallback and keep the report usable without an API key.
"""

EXPLAIN = {
    "plant_balance": dict(
        why="If total feeds and products differ, mass is being created or lost somewhere. With every unit "
            "balanced, this usually means a recycle loop did not converge before the file was saved.",
        action="Re-run the flowsheet and confirm all recycle blocks converged; check the recycle tear streams.",
        hint="Add up every feed and every product. Do they match? If not, look at your recycle loops.",
        reflect="Which recycle loop in your flowsheet could cause this, and how did you confirm it converged?"),
    "mass_balance": dict(
        why="A unit that does not conserve mass cannot represent real equipment; downstream results are unreliable.",
        action="Check the unit's inlet and outlet streams; look for a recycle or a stream edited after solving.",
        hint="Compare the total flow into and out of this unit.",
        reflect="Why might this unit's outlet not match its inlets after the simulation converged?"),
    "component_balance": dict(
        why="Without reaction, each component must leave in the same amount it enters.",
        action="Identify the component named in the evidence and trace where it is lost or gained.",
        hint="Track the named component through this unit.",
        reflect="Is there any reason this component should be created or destroyed here?"),
    "energy_balance": dict(
        why="Enthalpy in plus duty must equal enthalpy out. A gap means the duty or a stream state is inconsistent.",
        action="Compare the energy stream value with the stream enthalpy change; check energy recycles.",
        hint="Compare the duty with the enthalpy change of the streams.",
        reflect="Where is the missing energy going, and is the duty you report the one the unit actually needs?"),
    "composition_consistency": dict(
        why="A stream's composition must agree with its own component flows. A mismatch means the numbers "
            "were edited after the simulation, often to make a purity look better.",
        action="Compare the reported composition with the simulation file; ask where the value came from.",
        hint="Divide each component flow by the total flow. Does it match the composition you reported?",
        reflect="Did any number in this stream change after the simulation was run?"),
    "physical_bounds": dict(
        why="Values outside physical limits mean the result is impossible, whatever else looks reasonable.",
        action="Correct the stream specification or the unit that produced it.",
        hint="Check this stream's specification for an impossible value.",
        reflect="What physical limit does this value break?"),
    "thermo_suitability": dict(
        why="The property method sets phase equilibrium and enthalpies. An unsuitable method gives "
            "plausible-looking but wrong separations and duties.",
        action="Confirm the method suits the components and conditions, or ask the student to justify it.",
        hint="Check that your property method suits your components (polar, gases, electrolytes) and pressure.",
        reflect="Why is your property method suitable for these components? Cite a source or rule of thumb."),
    "assumptions": dict(
        why="Simplifying assumptions are acceptable only when stated and justified.",
        action="Check whether the report states and justifies this assumption.",
        hint="State this assumption in your report and explain why it is acceptable.",
        reflect="What would change in your design if this assumption were removed?"),
    "operating_conditions": dict(
        why="Conditions outside normal practice may be infeasible or unsafe for real equipment.",
        action="Check whether the condition is intended and justified in the report.",
        hint="Compare this condition with typical industrial practice.",
        reflect="Is this condition achievable with real equipment? What would you change?"),
    "structure": dict(
        why="An incomplete or unsolved flowsheet cannot give reliable results.",
        action="Ask for a fully solved flowsheet.",
        hint="Make sure every unit is connected and solved before exporting results.",
        reflect="Is every unit in your flowsheet solved without warnings?"),
}

GENERAL_REFLECTION = [
    "What is the engineering significance of your key results (purity, recovery, duty, power)?",
    "Which assumptions did you make, and how did you justify each one?",
    "Did you check any result against a hand calculation or literature value?",
    "Which result surprised you, and did you investigate it rather than accept it?",
]
