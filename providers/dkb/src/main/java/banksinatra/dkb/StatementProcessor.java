package banksinatra.dkb;

import java.nio.file.Path;
import java.util.Collection;
import java.util.Optional;

final class StatementProcessor {
    private final StatementStore store;
    private final ReceiptSender receiptSender;

    StatementProcessor(StatementStore store, ReceiptSender receiptSender) {
        this.store = store;
        this.receiptSender = receiptSender;
    }

    Optional<Path> processNewest(Collection<Statement> statements) {
        Optional<Statement> selected = StatementSelection.newest(statements);
        if (selected.isEmpty()) {
            return Optional.empty();
        }

        Statement statement = selected.orElseThrow();
        StoredStatement stored = store.save(statement);
        if (!stored.receiptConfirmed()) {
            receiptSender.send(statement);
            store.markReceiptConfirmed(statement);
        }
        return Optional.of(stored.path());
    }
}
