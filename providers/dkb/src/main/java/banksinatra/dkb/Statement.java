package banksinatra.dkb;

import java.time.LocalDate;
import java.util.Arrays;
import java.util.Objects;

record Statement(
    String iban,
    int year,
    int number,
    LocalDate statementDate,
    String originalFilename,
    byte[] pdf,
    byte[] receipt
) {
    Statement {
        Objects.requireNonNull(iban, "iban");
        Objects.requireNonNull(statementDate, "statementDate");
        Objects.requireNonNull(originalFilename, "originalFilename");
        pdf = Arrays.copyOf(Objects.requireNonNull(pdf, "pdf"), pdf.length);
        receipt = Arrays.copyOf(
            Objects.requireNonNull(receipt, "receipt"),
            receipt.length
        );
    }

    @Override
    public byte[] pdf() {
        return Arrays.copyOf(pdf, pdf.length);
    }

    @Override
    public byte[] receipt() {
        return Arrays.copyOf(receipt, receipt.length);
    }

    String key() {
        if (year > 0 && number > 0) {
            return iban + ":" + year + ":" + number;
        }
        return (
            iban +
            ":" +
            statementDate +
            ":" +
            originalFilename
        );
    }
}
