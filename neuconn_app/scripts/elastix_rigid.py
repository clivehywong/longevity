#!/usr/bin/env python3
"""Run deterministic rigid Elastix registration or apply its saved transform.

Run with the Python interpreter from the isolated ITK-Elastix environment.
This script intentionally lives outside the app process so NeuConn does not need
ITK installed in its own Python environment.
"""

from __future__ import annotations

import argparse
from pathlib import Path

import itk


def _read_float(path: Path):
    return itk.imread(str(path), pixel_type=itk.F)


def _registration_parameters(seed: int):
    parameters = itk.ParameterObject.New()
    parameter_map = parameters.GetDefaultParameterMap("rigid")
    parameter_map["NumberOfResolutions"] = ["3"]
    parameter_map["RandomSeed"] = [str(seed)]
    parameter_map["FixedInternalImagePixelType"] = ["float"]
    parameter_map["MovingInternalImagePixelType"] = ["float"]
    parameter_map["ResultImagePixelType"] = ["float"]
    parameter_map["DefaultPixelValue"] = ["0"]
    parameters.SetParameterMap(parameter_map)
    return parameters


def register(args: argparse.Namespace) -> None:
    parameters = _registration_parameters(args.seed)
    registered, transform = itk.elastix_registration_method(
        fixed_image=_read_float(args.reference),
        moving_image=_read_float(args.moving),
        parameter_object=parameters,
        number_of_threads=args.threads,
        log_to_console=False,
    )
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.transform.parent.mkdir(parents=True, exist_ok=True)
    itk.imwrite(registered, str(args.out))
    transform.WriteParameterFile(str(args.transform))


def _set_output_grid(parameters, reference) -> None:
    region = reference.GetLargestPossibleRegion()
    values = {
        "Index": list(region.GetIndex()),
        "Size": list(region.GetSize()),
        "Spacing": list(reference.GetSpacing()),
        "Origin": list(reference.GetOrigin()),
        "Direction": list(itk.array_from_matrix(reference.GetDirection()).ravel()),
    }
    for key, value in values.items():
        parameters.SetParameter(key, [str(item) for item in value])


def apply(args: argparse.Namespace) -> None:
    parameters = itk.ParameterObject.New()
    parameters.ReadParameterFile(str(args.transform))
    _set_output_grid(parameters, _read_float(args.reference))
    parameters.SetParameter("DefaultPixelValue", ["0"])
    parameters.SetParameter("ResultImagePixelType", ["float32"])
    if args.interpolation == "nearest":
        parameters.SetParameter(
            "ResampleInterpolator", ["FinalNearestNeighborInterpolator"]
        )
    else:
        parameters.SetParameter("ResampleInterpolator", ["FinalBSplineInterpolator"])
        parameters.SetParameter("FinalBSplineInterpolationOrder", ["1"])
    result = itk.transformix_filter(
        moving_image=_read_float(args.moving),
        transform_parameter_object=parameters,
        log_to_console=False,
    )
    args.out.parent.mkdir(parents=True, exist_ok=True)
    itk.imwrite(result, str(args.out))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)

    register_parser = commands.add_parser("register")
    register_parser.add_argument("--reference", type=Path, required=True)
    register_parser.add_argument("--moving", type=Path, required=True)
    register_parser.add_argument("--out", type=Path, required=True)
    register_parser.add_argument("--transform", type=Path, required=True)
    register_parser.add_argument("--seed", type=int, default=42)
    register_parser.add_argument("--threads", type=int, default=4)
    register_parser.set_defaults(func=register)

    apply_parser = commands.add_parser("apply")
    apply_parser.add_argument("--reference", type=Path, required=True)
    apply_parser.add_argument("--moving", type=Path, required=True)
    apply_parser.add_argument("--transform", type=Path, required=True)
    apply_parser.add_argument("--out", type=Path, required=True)
    apply_parser.add_argument(
        "--interpolation", choices=("linear", "nearest"), default="linear"
    )
    apply_parser.set_defaults(func=apply)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
