import java.io.BufferedWriter;
import java.io.IOException;
import java.io.OutputStreamWriter;
import java.io.PrintWriter;
import java.io.RandomAccessFile;
import java.nio.charset.StandardCharsets;
import java.nio.file.Path;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import jdk.jfr.consumer.RecordedEvent;
import jdk.jfr.consumer.RecordedFrame;
import jdk.jfr.consumer.RecordedStackTrace;
import jdk.jfr.consumer.RecordedThread;
import jdk.jfr.consumer.RecordingFile;

/**
 * The stack samples of a recording, compactly (spw/stack_samples.py runs this file with the tooling JDK's java and reads its output).
 * `jfr print --json` takes about 3 KB per frame, gigabytes for a few minutes of play. Lines, tab-separated:
 * C id class; S id cut(0/1) class-ids (comma-separated, top frame first); T id java-thread-id name; E event thread-id stack-id;
 * and a last line END count closed|open lost, so a reader can tell a whole output from a cut one (`lost`: jdk.DataLoss events). Id 0
 * is "none".
 *
 * "open": the JVM was killed before it closed the recording. Its last chunk is then marked as still being written, and the JDK's
 * reader, once the chunk has no event left, waits for more and gives up with STILL_WRITTEN (JDK 25: RecordingFile.findNext asks
 * isLastChunk). Missing are what came after the last flush (every second by default) and one event, which readEvent had read ahead.
 * The same message also comes from a chunk that was being updated when the JVM died, or an open one in the middle of the file, and
 * then whole chunks are lost: so the chunk headers must show that only the last chunk is open (review of BridgeForge 94.G6).
 */
public final class StackSamples {
    private static final String STILL_WRITTEN = "Recording file is stuck in locked stream state.";

    private final Map<String, Integer> classes = new HashMap<>();
    private final Map<String, Integer> stacks = new HashMap<>();
    private final Map<String, Integer> threads = new HashMap<>();
    private final PrintWriter out;

    private StackSamples(PrintWriter out) {
        this.out = out;
    }

    public static void main(String[] args) throws Exception {
        if (Runtime.version().feature() < 25) {
            // On the Windows runner's older default JDK the recording of a killed JVM read as a closed one (2026-12-24).
            System.err.println("StackSamples needs JDK 25 or newer; this is " + Runtime.version());
            System.exit(3);
        }
        try (PrintWriter out = new PrintWriter(new BufferedWriter(new OutputStreamWriter(System.out, StandardCharsets.UTF_8)))) {
            new StackSamples(out).run(Path.of(args[0]));
        }
    }

    private void run(Path recording) throws Exception {
        long count = 0;
        long lost = 0;
        boolean closed = true;
        try (RecordingFile file = new RecordingFile(recording)) {
            while (file.hasMoreEvents()) {
                RecordedEvent event = file.readEvent();
                String type = event.getEventType().getName();
                if (type.equals("jdk.DataLoss")) {
                    lost++;
                }
                if (!type.equals("jdk.ExecutionSample") && !type.equals("jdk.NativeMethodSample")) {
                    continue;
                }
                int thread = thread(event.getThread("sampledThread"));
                int stack = stack(event.getStackTrace());
                out.print("E\t" + type + "\t" + thread + "\t" + stack + "\n");
                count++;
            }
        } catch (IOException e) {
            if (count == 0 || !STILL_WRITTEN.equals(e.getMessage()) || !onlyTheLastChunkIsOpen(recording)) {
                throw e;
            }
            closed = false;
        }
        out.print("END\t" + count + "\t" + (closed ? "closed" : "open") + "\t" + lost + "\n");
        if (out.checkError()) {
            throw new IllegalStateException("could not write the samples");
        }
    }

    /** Chunk header: magic FLR\0, its size at byte 8, at byte 64 its state: 0 finished, 255 being updated, else still written. */
    private static boolean onlyTheLastChunkIsOpen(Path recording) throws IOException {
        try (RandomAccessFile file = new RandomAccessFile(recording.toFile(), "r")) {
            long at = 0;
            int state = 0;
            while (at + 68 <= file.length()) {
                file.seek(at);
                if (file.readInt() != 0x464C5200) {
                    break;  // what follows the last flush of the open chunk
                }
                if (state != 0) {
                    return false;  // an open chunk with another after it
                }
                file.seek(at + 8);
                long size = file.readLong();
                file.seek(at + 64);
                state = file.readUnsignedByte();
                if (size <= 0) {
                    break;
                }
                at += size;
            }
            return state != 0 && state != 255;
        }
    }

    private static String plain(String name) {
        return name.replaceAll("[\\p{Cntrl}\\u0085\\u2028\\u2029]", " ");
    }

    private int thread(RecordedThread thread) {
        String name = thread == null ? null : thread.getJavaName() != null ? thread.getJavaName() : thread.getOSName();
        if (name == null) {
            return 0;
        }
        return id(threads, "T", thread.getJavaThreadId() + "\t" + plain(name));
    }

    private int stack(RecordedStackTrace trace) {
        if (trace == null) {
            return 0;
        }
        StringBuilder ids = new StringBuilder(trace.isTruncated() ? "1\t" : "0\t");
        List<RecordedFrame> frames = trace.getFrames();
        for (int i = 0; i < frames.size(); i++) {
            String name = frames.get(i).getMethod().getType().getName();
            ids.append(i == 0 ? "" : ",").append(id(classes, "C", plain(name)));
        }
        return id(stacks, "S", ids.toString());
    }

    private int id(Map<String, Integer> known, String kind, String value) {
        Integer id = known.get(value);
        if (id == null) {
            id = known.size() + 1;
            known.put(value, id);
            out.print(kind + "\t" + id + "\t" + value + "\n");
        }
        return id;
    }
}
