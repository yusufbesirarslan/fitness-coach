#!/usr/bin/env python3
"""Founder-side access proof for `flask analytics-report --proof-stdin` (#547 IMPLEMENTATION-02 FD-6).

Runs on the founder's own machine with a profile that assumes
``axisai-prod-analytics-reporter`` WITH MFA, e.g. in ~/.aws/config::

    [profile axisai-reporter]
    source_profile = axisai-login
    role_arn = arn:aws:iam::852128326881:role/axisai-prod-analytics-reporter
    role_session_name = axisai-yusuf-dev
    mfa_serial = <the founder's MFA device ARN>
    duration_seconds = 3600
    region = eu-central-1

Prints ONE line: two SigV4 query-presigned URLs valid for 5 minutes. Paste it
into the report session when the command waits on stdin. The line carries
the temporary session token; never store, share or post it. Nothing here
calls AWS except to resolve the role session's credentials.
"""
import argparse
import json

REGION = "eu-central-1"
TOPIC = "arn:aws:sns:eu-central-1:852128326881:axisai-prod-analytics-alerts"
EXPIRES = 300


def proof(session):
    sts = session.client("sts", region_name=REGION,
                         endpoint_url=f"https://sts.{REGION}.amazonaws.com")
    sns = session.client("sns", region_name=REGION,
                         endpoint_url=f"https://sns.{REGION}.amazonaws.com")
    return {
        "identity": sts.generate_presigned_url("get_caller_identity", ExpiresIn=EXPIRES,
                                               HttpMethod="GET"),
        "gate": sns.generate_presigned_url("get_topic_attributes",
                                           Params={"TopicArn": TOPIC},
                                           ExpiresIn=EXPIRES, HttpMethod="GET"),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--profile", default="axisai-reporter")
    args = parser.parse_args(argv)
    import boto3
    print(json.dumps(proof(boto3.session.Session(profile_name=args.profile)),
                     separators=(",", ":")))


if __name__ == "__main__":
    main()
