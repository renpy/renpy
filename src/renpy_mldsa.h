/*
 * Copyright 2004-2026 Tom Rothamel <pytom@bishoujo.us>
 *
 * Permission is hereby granted, free of charge, to any person
 * obtaining a copy of this software and associated documentation files
 * (the "Software"), to deal in the Software without restriction,
 * including without limitation the rights to use, copy, modify, merge,
 * publish, distribute, sublicense, and/or sell copies of the Software,
 * and to permit persons to whom the Software is furnished to do so,
 * subject to the following conditions:
 *
 * The above copyright notice and this permission notice shall be
 * included in all copies or substantial portions of the Software.
 *
 * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND,
 * EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF
 * MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND
 * NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE
 * LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION
 * OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION
 * WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.
 */

/*
 * Builds the vendored mldsa-native library (in mldsa-native/) as part of the
 * translation unit that includes this file, configured for ML-DSA-65. This
 * is included by renpy/mldsa.pyx, and should not be included anywhere else.
 */

#ifndef RENPY_MLDSA_H
#define RENPY_MLDSA_H

/* The parameter set. Ren'Py only supports ML-DSA-65. */
#define MLD_CONFIG_PARAMETER_SET 65

/* The prefix of the API functions, giving names like renpy_mldsa_verify. */
#define MLD_CONFIG_NAMESPACE_PREFIX renpy_mldsa

/*
 * The library includes its configuration file by a bare name, which is only
 * found if its directory is on the include path. Name the file relative to
 * src/ instead, so no extra include path is needed.
 */
#define MLD_CONFIG_FILE "mldsa-native/mldsa_native_config.h"

/*
 * Leave out the functions that call a user-supplied randombytes(). The
 * caller passes randomness to the remaining functions.
 */
#define MLD_CONFIG_NO_RANDOMIZED_API

/*
 * Make every symbol in the library static, so nothing can conflict with
 * other code that is linked into the same binary.
 */
#define MLD_CONFIG_INTERNAL_API_QUALIFIER static
#define MLD_CONFIG_EXTERNAL_API_QUALIFIER static

#include "mldsa-native/mldsa_native.c"

/*
 * mldsa_native.c ends by undefining the library's macros, including the size
 * constants and the names of the API functions. Including the header again
 * defines them again.
 */
#include "mldsa-native/mldsa_native.h"

#endif /* RENPY_MLDSA_H */
