package banksinatra.dkb;

import com.fasterxml.jackson.core.type.TypeReference;
import com.fasterxml.jackson.databind.ObjectMapper;
import java.io.IOException;
import java.nio.ByteBuffer;
import java.nio.channels.FileChannel;
import java.nio.file.AtomicMoveNotSupportedException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardCopyOption;
import java.nio.file.StandardOpenOption;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.HashMap;
import java.util.HexFormat;
import java.util.Map;
import java.util.regex.Pattern;

final class StatementStore {
    private static final Pattern CONTROL_OR_SEPARATOR = Pattern.compile(
        "[\\x00-\\x1f/:\\\\]"
    );
    private static final ObjectMapper JSON = new ObjectMapper();
    private static final TypeReference<Map<String, StateEntry>> STATE_TYPE =
        new TypeReference<>() {};

    private final Path destination;
    private final boolean destinationYear;
    private final Path statePath;

    StatementStore(Path destination, boolean destinationYear) {
        this.destination = destination.toAbsolutePath().normalize();
        this.destinationYear = destinationYear;
        this.statePath = this.destination.resolve(".dkb-kontoauszug.json");
    }

    Path target(Statement statement) {
        String original = safeFilename(statement.originalFilename());
        if (!original.toLowerCase().endsWith(".pdf")) {
            original += ".pdf";
        }
        Path folder = destinationYear
            ? destination.resolve(
                Integer.toString(statement.statementDate().getYear())
            )
            : destination;
        Path target = folder.resolve(
            "%s DKB %s".formatted(statement.statementDate(), original)
        ).normalize();
        if (!target.startsWith(destination)) {
            throw new IllegalArgumentException("Invalid statement filename");
        }
        return target;
    }

    StoredStatement save(Statement statement) {
        byte[] pdf = statement.pdf();
        validatePdf(pdf);
        String expectedHash = sha256(pdf);
        Path path = target(statement);

        try {
            Files.createDirectories(path.getParent());
            if (Files.exists(path)) {
                String existingHash = sha256(Files.readAllBytes(path));
                if (!existingHash.equals(expectedHash)) {
                    throw new IllegalStateException(
                        "Statement file conflict"
                    );
                }
            } else {
                atomicWrite(path, pdf);
            }

            String actualHash = sha256(Files.readAllBytes(path));
            if (!actualHash.equals(expectedHash)) {
                throw new IOException(
                    "Statement checksum mismatch"
                );
            }

            Map<String, StateEntry> state = readState();
            StateEntry previous = state.get(statement.key());
            boolean confirmed =
                previous != null &&
                previous.sha256().equals(expectedHash) &&
                previous.receiptConfirmed();
            state.put(
                statement.key(),
                new StateEntry(
                    destination.relativize(path).toString(),
                    expectedHash,
                    confirmed
                )
            );
            writeState(state);
            return new StoredStatement(path, expectedHash, confirmed);
        } catch (IOException exception) {
            throw new IllegalStateException(
                "Cannot store statement safely",
                exception
            );
        }
    }

    boolean isStored(Statement statement) {
        try {
            StateEntry entry = readState().get(statement.key());
            if (entry == null) {
                return false;
            }
            Path path = destination.resolve(entry.filename()).normalize();
            return (
                path.startsWith(destination) &&
                Files.isRegularFile(path) &&
                sha256(Files.readAllBytes(path)).equals(entry.sha256())
            );
        } catch (IOException exception) {
            throw new IllegalStateException(
                "Cannot verify statement state",
                exception
            );
        }
    }

    void markReceiptConfirmed(Statement statement) {
        Map<String, StateEntry> state = readState();
        StateEntry entry = state.get(statement.key());
        if (entry == null || !isStored(statement)) {
            throw new IllegalStateException(
                "Store the statement before acknowledging it"
            );
        }
        state.put(
            statement.key(),
            new StateEntry(entry.filename(), entry.sha256(), true)
        );
        writeState(state);
    }

    private Map<String, StateEntry> readState() {
        if (!Files.exists(statePath)) {
            return new HashMap<>();
        }
        try {
            return new HashMap<>(
                JSON.readValue(Files.readAllBytes(statePath), STATE_TYPE)
            );
        } catch (IOException exception) {
            throw new IllegalStateException(
                "Cannot read state",
                exception
            );
        }
    }

    private void writeState(Map<String, StateEntry> state) {
        try {
            Files.createDirectories(statePath.getParent());
            atomicWrite(
                statePath,
                JSON.writerWithDefaultPrettyPrinter().writeValueAsBytes(state)
            );
        } catch (IOException exception) {
            throw new IllegalStateException(
                "Cannot write state",
                exception
            );
        }
    }

    private static void atomicWrite(Path target, byte[] data)
        throws IOException {
        Path temporary = Files.createTempFile(
            target.getParent(),
            "." + target.getFileName(),
            ".tmp"
        );
        try {
            try (
                FileChannel channel = FileChannel.open(
                    temporary,
                    StandardOpenOption.WRITE,
                    StandardOpenOption.TRUNCATE_EXISTING
                )
            ) {
                ByteBuffer buffer = ByteBuffer.wrap(data);
                while (buffer.hasRemaining()) {
                    channel.write(buffer);
                }
                channel.force(true);
            }
            try {
                Files.move(
                    temporary,
                    target,
                    StandardCopyOption.ATOMIC_MOVE
                );
            } catch (AtomicMoveNotSupportedException exception) {
                Files.move(temporary, target);
            }
        } finally {
            Files.deleteIfExists(temporary);
        }
    }

    private static String safeFilename(String input) {
        String[] pathParts = input.split("[/\\\\]");
        String basename = pathParts.length == 0
            ? input
            : pathParts[pathParts.length - 1];
        String normalized = CONTROL_OR_SEPARATOR
            .matcher(basename)
            .replaceAll("_");
        while (normalized.startsWith(".")) {
            normalized = normalized.substring(1);
        }
        normalized = normalized.trim();
        return normalized.isEmpty() ? "Kontoauszug.pdf" : normalized;
    }

    private static void validatePdf(byte[] pdf) {
        byte[] prefix = "%PDF-".getBytes();
        if (pdf.length < prefix.length) {
            throw new IllegalArgumentException(
                "Invalid statement PDF"
            );
        }
        for (int index = 0; index < prefix.length; index++) {
            if (pdf[index] != prefix[index]) {
                throw new IllegalArgumentException(
                    "Invalid statement PDF"
                );
            }
        }
    }

    private static String sha256(byte[] data) {
        try {
            return HexFormat.of().formatHex(
                MessageDigest.getInstance("SHA-256").digest(data)
            );
        } catch (NoSuchAlgorithmException exception) {
            throw new IllegalStateException("SHA-256 unavailable", exception);
        }
    }

    private record StateEntry(
        String filename,
        String sha256,
        boolean receiptConfirmed
    ) {}
}
