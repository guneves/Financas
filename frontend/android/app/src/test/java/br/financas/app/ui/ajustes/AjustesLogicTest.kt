package br.financas.app.ui.ajustes

import br.financas.app.data.CategoryDto
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class AjustesLogicTest {
    private fun cat(
        id: String,
        name: String,
        kind: String = "EXPENSE",
        parent: String? = null,
        archived: Boolean = false,
    ) = CategoryDto(
        id = id,
        name = name,
        kind = kind,
        parentId = parent?.let { "p-$it" },
        parentName = parent,
        archivedAt = if (archived) "2026-01-01" else null,
    )

    private fun labels(group: AjustesLogic.CategoryGroup) = group.categories.map(AjustesLogic::categoryLabel)

    @Test
    fun expensesThenIncomesEachSortedByName() {
        val groups = AjustesLogic.categoryGroups(
            listOf(
                cat("1", "Salário", "INCOME"),
                cat("2", "Transporte"),
                cat("3", "Alimentação"),
                cat("4", "Dividendos", "INCOME"),
                cat("5", "Casa"),
            ),
        )
        assertEquals(listOf("EXPENSE", "INCOME"), groups.map { it.kind })
        assertEquals(listOf("Alimentação", "Casa", "Transporte"), labels(groups[0]))
        assertEquals(listOf("Dividendos", "Salário"), labels(groups[1]))
    }

    @Test
    fun accentsAndCaseDoNotChangeTheOrder() {
        val groups = AjustesLogic.categoryGroups(listOf(cat("1", "educação"), cat("2", "Éter"), cat("3", "Ateliê"), cat("4", "Eletro")))
        assertEquals(listOf("Ateliê", "educação", "Eletro", "Éter"), labels(groups.single()))
    }

    @Test
    fun aSubcategoryComesRightBelowItsParent() {
        val groups = AjustesLogic.categoryGroups(
            listOf(cat("1", "Casamento"), cat("2", "Luz", parent = "Casa"), cat("3", "Casa"), cat("4", "Água", parent = "Casa")),
        )
        assertEquals(listOf("Casa", "Casa › Água", "Casa › Luz", "Casamento"), labels(groups.single()))
    }

    @Test
    fun archivedGoToTheEndOfTheirGroup() {
        val groups = AjustesLogic.categoryGroups(
            listOf(cat("1", "Academia", archived = true), cat("2", "Mercado"), cat("3", "Bônus", "INCOME", archived = true), cat("4", "Salário", "INCOME")),
        )
        assertEquals(listOf("Mercado", "Academia"), labels(groups[0]))
        assertEquals(listOf("Salário", "Bônus"), labels(groups[1]))
    }

    @Test
    fun bothAndUnknownKindsComeLastAndEmptyGroupsAreLeftOut() {
        val groups = AjustesLogic.categoryGroups(
            listOf(cat("1", "Ajuste", "BOTH"), cat("2", "Salário", "INCOME"), cat("3", "Outro", "WEIRD")),
        )
        assertEquals(listOf("INCOME", "BOTH", "WEIRD"), groups.map { it.kind })
        assertTrue(AjustesLogic.categoryGroups(emptyList()).isEmpty())
    }
}
