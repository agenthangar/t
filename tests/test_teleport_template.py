"""Offline guardrails for the proposed acceptance host. No AWS calls."""
import json
from pathlib import Path
import re


def test_disposable_host_has_one_operator_and_no_instance_role():
    template = json.loads((Path(__file__).resolve().parents[1] /
                           'scripts/teleport-test-host/host.json').read_text())
    operator = template['Parameters']['OperatorCidr']
    assert 'Default' not in operator
    assert re.fullmatch(operator['AllowedPattern'], '192.0.2.1/32')
    assert not re.fullmatch(operator['AllowedPattern'], '0.0.0.0/0')
    resources = template['Resources']
    assert not any(r['Type'].startswith('AWS::IAM::') for r in resources.values())
    group = resources['SecurityGroup']['Properties']
    assert group['SecurityGroupIngress'] == [
        dict(IpProtocol='tcp', FromPort=port, ToPort=port, CidrIp={'Ref': 'OperatorCidr'})
        for port in (22, 443)
    ]
    host = resources['Host']['Properties']
    assert 'IamInstanceProfile' not in host
    assert host['MetadataOptions']['HttpTokens'] == 'required'
    assert host['InstanceInitiatedShutdownBehavior'] == 'terminate'
    disk, = host['BlockDeviceMappings']
    assert disk['Ebs']['DeleteOnTermination'] and disk['Ebs']['Encrypted']
