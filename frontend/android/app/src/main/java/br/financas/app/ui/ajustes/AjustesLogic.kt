package br.financas.app.ui.ajustes

import br.financas.app.data.CategoryDto
import java.text.Collator
import java.util.Locale

/** Regras puras da tela de Ajustes (sem Compose), testadas na JVM. */
object AjustesLogic {
    /** Um grupo da lista de categorias: o tipo (EXPENSE, INCOME, BOTH...) e as categorias dele. */
    data class CategoryGroup(val kind: String, val categories: List<CategoryDto>)

    private val KIND_ORDER = listOf("EXPENSE", "INCOME", "BOTH")

    /** O nome como a linha mostra: "Pai › Filha" numa subcategoria. */
    fun categoryLabel(category: CategoryDto): String =
        if (category.parentName.isNullOrEmpty()) category.name else "${category.parentName} › ${category.name}"

    /**
     * As categorias em grupos: Despesas, depois Receitas, depois Ambos (e um tipo desconhecido no
     * fim), so os grupos com alguma. Dentro do grupo, as ativas antes das arquivadas, cada parte em
     * ordem alfabetica do nome da linha (sem diferenciar maiuscula nem acento), e a subcategoria
     * logo abaixo do pai.
     */
    fun categoryGroups(categories: List<CategoryDto>): List<CategoryGroup> {
        val collator = Collator.getInstance(Locale("pt", "BR")).apply { strength = Collator.PRIMARY }
        // Pai, depois filha: o Collator ignora o espaco e o "›", entao nao basta comparar a linha.
        val order = compareBy<CategoryDto> { it.isArchived }
            .thenComparator { a, b -> collator.compare(a.parentName.orEmpty().ifEmpty { a.name }, b.parentName.orEmpty().ifEmpty { b.name }) }
            .thenBy { !it.parentName.isNullOrEmpty() }
            .thenComparator { a, b -> collator.compare(a.name, b.name) }
        val byKind = categories.groupBy { it.kind }
        val kinds = KIND_ORDER + byKind.keys.filter { it !in KIND_ORDER }.sorted()
        return kinds.mapNotNull { kind ->
            byKind[kind]?.takeIf { it.isNotEmpty() }?.let { CategoryGroup(kind, it.sortedWith(order)) }
        }
    }
}
