"""Source revisions copied into the example workspace for parent/child diffs."""


BASELINE = """def matmul(left, right):
    rows, depth, columns = len(left), len(right), len(right[0])
    output = [[0] * columns for _ in range(rows)]
    for row in range(rows):
        for column in range(columns):
            total = 0
            for inner in range(depth):
                total += left[row][inner] * right[inner][column]
            output[row][column] = total
    return output
"""

ROW_ACCUMULATE = """def matmul(left, right):
    output = []
    for row in left:
        result = [0] * len(right[0])
        for value, weights in zip(row, right):
            for column, weight in enumerate(weights):
                result[column] += value * weight
        output.append(result)
    return output
"""

TRANSPOSE_DOT = """def matmul(left, right):
    columns = list(zip(*right))
    return [[sum(map(mul, row, column)) for column in columns] for row in left]
"""
TRANSPOSED = "from operator import mul\n\n\n" + TRANSPOSE_DOT

UNROLLED_ALIGNED = """def matmul(left, right):
    columns = list(zip(*right))
    depth = len(right)
    aligned = depth // 4 * 4

    def dot(row, column):
        total = 0
        for inner in range(0, aligned, 4):
            total += (row[inner] * column[inner]
                      + row[inner + 1] * column[inner + 1]
                      + row[inner + 2] * column[inner + 2]
                      + row[inner + 3] * column[inner + 3])
        return total

    return [[dot(row, column) for column in columns] for row in left]
"""
UNROLLED_WITH_TAIL = UNROLLED_ALIGNED.replace(
    "        return total\n",
    "        for inner in range(aligned, depth):\n"
    "            total += row[inner] * column[inner]\n"
    "        return total\n",
)

BITPLANE_ENCODING = """# Each byte in the input is one unsigned 4-bit value.
BIT_TABLES = tuple(bytes(48 + ((value >> bit) & 1) for value in range(256))
                   for bit in range(4))


def bitplanes(values):
    data = bytes(values)
    return tuple(int(data.translate(table), 2) for table in BIT_TABLES)
"""

BITPLANE_MATMUL = """def matmul(left, right):
    columns = [bitplanes(column) for column in zip(*right)]
    return [[dot(row, column) for column in columns] for row in map(bitplanes, left)]
"""

BITPLANES = BITPLANE_ENCODING + "\n\n" + """def dot(left, right):
    # A set bit in both planes contributes 2**(left_bit + right_bit).
    return sum((left_mask & right_mask).bit_count() << (left_bit + right_bit)
               for left_bit, left_mask in enumerate(left)
               for right_bit, right_mask in enumerate(right))
""" + "\n\n" + BITPLANE_MATMUL

GROUPED_BITPLANES = BITPLANE_ENCODING + "\n\n" + """def dot(left, right):
    # Group plane intersections with the same power-of-two weight.
    a0, a1, a2, a3 = left
    b0, b1, b2, b3 = right
    return ((a0 & b0).bit_count()
            + (((a0 & b1).bit_count() + (a1 & b0).bit_count()) << 1)
            + (((a0 & b2).bit_count() + (a1 & b1).bit_count() + (a2 & b0).bit_count()) << 2)
            + (((a0 & b3).bit_count() + (a1 & b2).bit_count()
                + (a2 & b1).bit_count() + (a3 & b0).bit_count()) << 3)
            + (((a1 & b3).bit_count() + (a2 & b2).bit_count() + (a3 & b1).bit_count()) << 4)
            + (((a2 & b3).bit_count() + (a3 & b2).bit_count()) << 5)
            + ((a3 & b3).bit_count() << 6))
""" + "\n\n" + BITPLANE_MATMUL

SHORT_DEPTH = 16
DISPATCHED = (
    "from operator import mul\n\n\n"
    + GROUPED_BITPLANES.replace("def matmul(", "def grouped_matmul(")
    + "\n\n" + TRANSPOSE_DOT.replace("def matmul(", "def transposed_matmul(")
    + f"""\n\nSHORT_DEPTH = {SHORT_DEPTH}


def matmul(left, right):
    if len(right) <= SHORT_DEPTH:
        return transposed_matmul(left, right)
    return grouped_matmul(left, right)
"""
)
