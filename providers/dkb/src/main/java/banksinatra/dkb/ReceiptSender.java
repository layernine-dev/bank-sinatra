package banksinatra.dkb;

@FunctionalInterface
interface ReceiptSender {
    void send(Statement statement);
}
