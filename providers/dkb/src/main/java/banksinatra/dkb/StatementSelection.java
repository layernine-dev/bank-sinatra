package banksinatra.dkb;

import java.util.Collection;
import java.util.Comparator;
import java.util.Optional;

final class StatementSelection {
    private StatementSelection() {}

    static Optional<Statement> newest(Collection<Statement> statements) {
        return statements
            .stream()
            .max(
                Comparator.comparingInt(Statement::year)
                    .thenComparingInt(Statement::number)
                    .thenComparing(Statement::statementDate)
            );
    }
}
