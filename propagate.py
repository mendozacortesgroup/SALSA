#!/usr/bin/env python
# coding: utf-8

# In[90]:
import sys

import argparse
import numpy as np
import pandas as pd
import re
import os
import shutil
import subprocess


# In[149]:


import base64
import os
import datetime
# import chemparse
import collections

timestamp_format = "%H:%M:%S %Y-%m-%d"

def generate_unique_id(length=5):
    return base64.b64encode(os.urandom(64)).decode().replace("/", "").replace("+", "")[:length]

def get_time():
    return datetime.datetime.now().strftime(timestamp_format)

def get_file_timestamp(path):
    int_timestamp = os.path.getmtime(path)
    return datetime.datetime.fromtimestamp(int_timestamp).strftime(timestamp_format)

# From stackoverflow.com/a/2158532
# Useful if you have iterables of different shapes and types (otherwise you can use np.concatenate)
def flatten_to_generator( nested_list ):
    for element in nested_list:
        if isinstance(element, collections.abc.Iterable) and not isinstance(element, (str, bytes)):
            yield from flatten_to_generator(element)
        else:
            yield element

# Useful if you have iterables of different shapes and types (otherwise you can use np.concatenate)
def flatten_to_list( *nested_list ):
    return(list(flatten_to_generator(nested_list)))

# Assumes string format of "key1:value1::key2:value2::key3:value3"
def str_to_dict(dict_string, value_type="int"):
    new_list = dict_string.split("::")
    new_dict = {}
    for pair in new_list:
        key, value = pair.split(":")
        if value_type == "int":
            value = int(value)
        new_dict[key] = value
    return new_dict
        
# Assumes string format of "key1:value1::key2:value2::key3:value3"
def dict_to_str(a_dict):
    dict_string = ""
    for key, value in a_dict.items():
        dict_string += "{}:{}::".format(key, value)
    return dict_string[:-2]


# In[ ]:



# Adapted from stackoverflow.com/a/41477104
class Logger(object):
    def __init__(self, filename):
        # This makes it so the Logger.terminal attribute accesses the sys.stdout object that 
        #     already existed when this Logger was initiated
        self.terminal = sys.stdout
        # This saves the existant sys.stderr so we can reset it after finished using this Logger
        self.error = sys.stderr
        # This opens a file for logging
        self.logfile = open(filename, "a")
        # 'sys.stdout = self' gives sys.stdout the Logger methods
        # Therefore whenever I print anything, the script accesses the Logger.write() method
        sys.stdout = self
        # 'sys.stderr = self' gives sys.stderr the Logger methods
        sys.stderr = self

    def write(self, message, logfile_only=False):
        if not logfile_only:
            # This writes to the sys.stdout object that existed before this Logger was initiated.
            # That prints output on the terminal.
            # Unfortunately that means both stderr and stdout are compressed to a new stdout.
            # However, this seems less important than the ability to save both stdout and stderr to a log file.
            self.terminal.write(message)
        # This writes to the log file
        self.logfile.write(message)

    def flush(self):
        # Apparently this needs to exist. Does nothing.
        pass
    
    def stop(self):
        # This closes the log file
        sys.stdout.logfile.close()
        # This resets sys.stdout as its initial value. Importantly, that means its write() method
        #     returns to its default state. If you don't do this and you print after you run this 
        #     Logger.stop() method, you will call the Logger.write() method instead of the default
        #     write() method. This will try to write to the log file which is already closed and 
        #     therefore will cause an error
        sys.stdout = sys.stdout.terminal
        # Same as above, but for stderr
        sys.stderr = sys.stderr.error


# In[132]:


def name_ion(element, charge):
    sign_string = "+" if charge >= 0 else "-"
    ion_name = element + str(abs(charge)) + sign_string
    return ion_name

def cost_function(elements, element_counts, charge_indices):
    charge_indices = np.array(charge_indices)
    
    ionic_charges = [ionic_charge_dict[elements[i]][charge_indices[i]] for i in range(len(elements))]
    net_abs_charge = abs(np.dot(element_counts, ionic_charges))
    cost_per_electron = 1000
    priority_cost = charge_indices.sum() #+ 0*(charge_indices.sum()**2 - charge_indices.dot(charge_indices)) / 2
    cost = net_abs_charge * cost_per_electron + priority_cost
    return net_abs_charge, cost

def find_best_charge_indices(elements, element_counts):
    charge_options_counts = [len(ionic_charge_dict[element]) for element in elements]
    charge_indices_candidates = [list(np.zeros(len(elements), dtype=np.int64))]
    charge_indices_candidates_evaluated = []
    best_charge_indices_candidates = []
    current_cost = np.inf
    best_cost = np.inf
    best_charge = np.inf
    cost_threshold = 1
    max_cost = 10000
    max_charge = 0.1
    suitable_candidate_found = False
    
    counter = 0
    while len(charge_indices_candidates) and current_cost:
        counter += 1

        charge_indices_candidate = charge_indices_candidates.pop(0)
        current_charge, current_cost  = cost_function(elements, element_counts, charge_indices_candidate)
        if current_cost <= cost_threshold:
            suitable_candidate_found = True

        if current_cost < best_cost:
            best_cost = current_cost
            best_charge_indices_candidates = [charge_indices_candidate]
            best_charge = current_charge
        elif current_cost == best_cost:
            best_charge_indices_candidates.append(charge_indices_candidate)
            best_charge = min(best_charge, current_charge)

        charge_indices_candidates_evaluated.append(list(charge_indices_candidate))

        if not suitable_candidate_found:
            for element_index in range(len(elements)):
                potential_charge_indices_candidate = charge_indices_candidate.copy()
                potential_charge_indices_candidate[element_index] += 1
                if potential_charge_indices_candidate[element_index] < charge_options_counts[element_index]:
                    if list(potential_charge_indices_candidate) not in charge_indices_candidates + charge_indices_candidates_evaluated:
                        if np.count_nonzero(potential_charge_indices_candidate) <= 1:
                            charge_indices_candidates.append(potential_charge_indices_candidate)

    #print("Tried {} charge_indices lists".format(len(charge_indices_candidates_evaluated)))
    #print("Lowest cost was {}".format(best_cost))
    
    if best_cost < max_cost and best_charge < max_charge:
        return best_charge_indices_candidates
    else:
        return []


def parse_compound_names(compound_names):
    elements_used = []
    compound_dicts = []
    for comp in compound_names:
        comp_dict=chemparse.parse_formula(comp)
        compound_dicts.append(comp_dict)
        for el, count in comp_dict.items():
            if el not in elements_used:
                elements_used.append(el)
    return elements_used, compound_dicts

# Using a systematic naming process should make searching easier
def argsort_parsed_ionic_array(parsed_ionic_array):
    a = parsed_ionic_array
    b = np.array([a[0], [-1*int(chg) for chg in a[1]], a[2]]) 
    c = np.array([tuple([*d]) for d in np.array(b).T],  dtype=[('el', 'U10'), ('charge', 'i8'), ('charge_sign', 'U10')])
    ordering = np.argsort(c, order=['charge_sign', 'charge','el'], axis=0)
    return ordering

def standardize_compound_names(compound_names):
    if type(compound_names) == str:
        compound_names = [compound_names]
    _, parsed_name_dicts = parse_compound_names(compound_names)
    standardized_names = []
    for parsed_name_dict in parsed_name_dicts:
        cant_standardize=False
        elements = list(parsed_name_dict.keys())
        counts = list(parsed_name_dict.values())
        # print(elements, counts)
        best_charge_indices = find_best_charge_indices( elements, counts)
        if len(best_charge_indices) > 1:
            print("Found multiple equally good options. Using the first one listed, arbitrarily.")
        elif len(best_charge_indices) == 0:
            print("Found no acceptable charge arrangements. Can't standardize this name.")
            cant_standardize=True
        if cant_standardize:
            standardized_name = "???"
        else:
            relative_charge_indices = best_charge_indices[0]
            ion_charges =  [ionic_charge_dict[elements[i]][relative_charge_indices[i]] for i in range(len(elements))]
            ion_names = [name_ion(elements[i], ion_charges[i]) for i in range(len(elements))]
            parsed_ionic_array = np.array(re.findall(r'([A-z]+)(\d*\.?\d+)(\+|\-)', " ".join(ion_names))).T
            naming_order = argsort_parsed_ionic_array(parsed_ionic_array)
            ordered_elements    = np.array(elements)[naming_order]
            ordered_composition = np.array(np.array(counts, dtype=int),dtype=str)[naming_order]
            filtered_ordered_composition = np.where(ordered_composition == "1", "",ordered_composition)
            standardized_name = "".join(np.array([ordered_elements, filtered_ordered_composition]).T.flatten())
        standardized_names.append(standardized_name)
    return standardized_names



# In[1]:


import ase
from ase.io import read

def save_best_USPEX_structure(results_dir):
    symmetrized_cifs = results_dir + "/symmetrized_structures.cif"
    best_individuals = results_dir + "/BESTIndividuals"
    best_only = results_dir + "/best_symmetrized_structure.cif"
    
    with open(best_individuals, 'r') as f:
        best_individual_index = f.readlines()[-1].split()[2]     
    
    saved_lines = []
    special_index = str(best_individual_index)
    with open(symmetrized_cifs, "r") as f:
        save_line = False
        for l in f.readlines():
            if "data_findsym-STRUC" in l:
                if special_index in l:
                    save_line = True
                else:
                    save_line = False
            if save_line:
                saved_lines.append(l)
    
    with open(best_only, 'w') as f:
        for l in saved_lines:
            f.write(l)
    return best_only


# In[135]:


# import chemparse

# element_charge_dict_filename = "Element_Charge_Dictionary.txt"
# atomic_symbol_dict ={}
# ionic_charge_dict = {}
# with open("../data/" + element_charge_dict_filename, "r") as element_charge_dict_file:
#     lines = element_charge_dict_file.readlines()
#     for line in lines:
#         line = line.split()
#         if line:
#             atomic_symbol = line[0]
#             atomic_number = int(line[1])
#             ionic_charges = line[2:]
#             atomic_symbol_dict[ atomic_number ] = atomic_symbol
#             ionic_charge_dict[ atomic_symbol ]  = tuple(int(q) for q in ionic_charges)
# n_elements = len(atomic_symbol_dict.keys())
# n_element_charge_pairs = sum(len(val) for val in ionic_charge_dict.values())

# possible_ions = []
# for element, charges in ionic_charge_dict.items():
#     possible_ions += [name_ion(element, charge) for charge in np.sort(charges)]
# n_possible_ions = len(possible_ions)
# possible_ion_index_dict         = {ion           :ion_index + 1 for ion_index, ion in enumerate(possible_ions)}
# possible_ion_index_dict_reverse = {ion_index + 1 :ion           for ion_index, ion in enumerate(possible_ions)}


# In[ ]:


# some_names = ["Ag4Br2S", "Ag1Br"]
# print(parse_compound_names(some_names))
# print(standardize_compound_names(some_names))


# In[151]:


columns = ["index", "compound_name", "compound_ID", "composition_dictionary", "source", "status", 
           "interpolated_property_dictionary", "interpolated_properties_in_target_region",
           "interpolated_properties_in_ideal_region", "parent_1_compound_name", "parent_1_fraction", 
           "parent_1_property_dictionary", "parent_2_compound_name", "parent_2_fraction", 
           "parent_2_property_dictionary", "USPEX_started", "new_USPEX_started", "USPEX_directory",
           "USPEX_archive_directory", "USPEX_status", "USPEX_update_timestamp", "USPEX_max_percent_done", 
           "USPEX_min_jobs_remaining", "USPEX_current_generation", "USPEX_generation_streak", 
           "stalled_in_USPEX", "USPEX_done", "USPEX_best_structure", "USPEX_best_enthalpy",
           "USPEX_best_property_dictionary", "USPEX_status_update_timestamp", "CRYSTAL_started", 
           "new_CRYSTAL_started", "CRYSTAL_directory", "CRYSTAL_input_file", "CRYSTAL_archive_directory", 
           "CRYSTAL_status", "CRYSTAL_SLURM_job_ID", "CRYSAL_update_timestamp", "CRYSTAL_done", 
           "CRYSTAL_output_structure", "CRYSTAL_output_energy", "CRYSTAL_output_property_dictionary", 
           "CRYSTAL_properties_in_target_region", "CRYSTAL_properties_in_ideal_region", 
           "CRYSTAL_status_update_timestamp", "champion_compound", "row_last_updated"]


# In[150]:


class InventoryRow:
    def __init__(self, pd_series):
        self.import_attributes_from_existing_row(pd_series)
        
    def generate_new_id(self, ID_list):
        self.compound_ID = ""
        while self.compound_ID in list(ID_list) + [""]:
            self.compound_ID = generate_unique_id()
        self.calculation_name = self.compound_name + "_" + self.compound_ID
        print("Assigned calculation_name {} at {}".format(self.calculation_name, get_time()))
        extant_IDs.append(self.compound_ID)
    
    def import_attributes_from_existing_row(self, pd_series):
        for key, value in pd_series.items():
            if value != "" :
                if "dictionary" in key:
                    self.__setattr__(key, str_to_dict(value) )
                else:
                    self.__setattr__(key,value)
    
    def propagate(self, ID_list):
        new_inventory_entry = False
        if not hasattr(self, "compound_ID"):
            new_inventory_entry = True
            self.generate_new_id(ID_list)

        if not hasattr(self, "source"):
            self.status = "Stalled because source undefined"
            print("Cannot propagate compound {} ({}) without 'source' information.".format(self.compound_name, self.compound_ID))
            return
        
        if new_inventory_entry:
            if self.source == "new_candidate_compound":
                self.setup_USPEX()
        elif not new_inventory_entry:
            if "USPEX" in self.status:
                self.propagate_USPEX()
            elif "CRYSTAL" in self.status:
                self.propagate_CRYSTAL()
        
    # setup_USPEX adapted from USPEX function in Marcus's ParallelUSPEX.py script
    def setup_USPEX(self):
        USPEX_directory = project_dir + "/USPEX/{}".format(self.calculation_name) 
        os.makedirs('{}'.format(USPEX_directory), exist_ok=True)
        self.USPEX_directory = USPEX_directory
        
        os.system('cp -r {}/* {}/'.format(USPEX_input_directory, self.USPEX_directory))
        
        for rootdir, dirs, files in os.walk(self.USPEX_directory):
            for f in files:
                path = rootdir + '/' + f
                
                # Rename title of INCAR files
                if "INCAR" in f:
                    os.system("sed -i 's/CALCULATION_NAME/{}/g' {}".format(self.calculation_name, path ))

                # Insert correct composition into INPUT.txt file
                if "INPUT.txt" in f:
                    atom_types_string  = " ".join(self.composition_dictionary.keys())
                    num_species_string = " ".join( [str(v) for v in self.composition_dictionary.values()])
                    os.system("sed -i 's/ATOM_TYPES/{}/g' {}".format( atom_types_string,  path ))
                    os.system("sed -i 's/NUM_SPECIES/{}/g' {}".format(num_species_string, path ))
                
                # Name jobs uniquely depending on the calculation
                if "submitJob_local.py" in f:
                    os.system("sed -i 's/CALCULATION_NAME/{}/g' {}".format(self.calculation_name, path ))
                if "USPEX_submission.slurm" in f:
                    os.system("sed -i 's/CALCULATION_NAME/{}/g' {}".format(self.calculation_name, path ))                    
        
        for element in self.composition_dictionary.keys():
            potcar_path = POTCAR_reference_directory + "/POTCAR_" + element
            if os.path.isfile(potcar_path):
                os.system("cp {} {}".format(potcar_path, self.USPEX_directory + "/Specific/"))
            else:
                print("Cannot begin USPEX calculation {} because no '{}' could be located.".format(self.calculation_name, potcar_path))
                self.status = "Stalled because POTCAR missing"
        
        self.USPEX_status="Waiting"
        self.status = "USPEX(Waiting)"
        self.USPEX_update_timestamp = get_file_timestamp(self.USPEX_directory)
        print("USPEX calculation directory {} created at {}".format(self.calculation_name, self.USPEX_update_timestamp) )
        self.USPEX_status_update_timestamp = get_time()

    def parse_USPEX_status_check(self, output_lines):
        for line in output_lines:
            if "This optimization is " in line:
                self.USPEX_max_percent_done = line.split("at most ")[1].split(" ")[0]
                self.USPEX_min_jobs_remaining = line.split("at least ")[1].split(" ")[0]
            elif "This is currenly on generation" in line:
                self.USPEX_current_generation = line.split("generation ")[1].split(" ")[0]
                self.USPEX_generation_streak = line.split(" previous")[0].split(" ")[-1]
    
    def propagate_USPEX(self):
        # Navigate to USPEX directory if possible
        if not os.path.isdir(self.USPEX_directory):
            print("Cannot propogate USPEX calculation {}, because directory {} does not exist.".format(self.calculation_name, self.USPEX_directory))
            self.status = "Stalled because USPEX directory missing"
            return
        else:      
            os.chdir(self.USPEX_directory)
        
        # What we do next will be based on the output of the USPEX_status_check script
        output_lines = subprocess.run(USPEX_check_status_script, stdout=subprocess.PIPE).stdout.decode('utf-8').split("\n")
        status = output_lines[1].split("\"")[1]

        if status == "Running":
            # The next if statement checks to make sure the USPEX calculation which the USPEX_status_check script thinks is running, is actually running with a job in SLURM
            running_correctly_check = (subprocess.run('squeue -j {} | wc -l'.format(self.USPEX_SLURM_job_ID), check=True, shell=True, stdout=subprocess.PIPE).stdout.decode('utf-8')[0] == "2")
            if not running_correctly_check:
                status = "Halted"
                
        if status == "Running":
            self.USPEX_status = status
            self.parse_USPEX_status_check(output_lines)
        elif status == "DONE":
            self.USPEX_status = status
            self.USPEX_done = True
            self.USPEX_SLURM_job_ID = ""
            best_USPEX_structure_path = save_best_USPEX_structure(self.USPEX_directory + "/results1/")
            self.USPEX_best_structure = best_USPEX_structure_path
            # self.USPEX_best_enthalpy = 
            # USPEX_best_property_dictionary = 
            self.setup_CRYSTAL(best_USPEX_structure_path)
            # Check if composition is the same as when you started
            # If not, create a new row
        elif status == "Waiting":
            # Don't resubmit when job is queued
            if self.USPEX_status == "Submitted":
                running_correctly_check = (subprocess.run('squeue -j {} | wc -l'.format(self.USPEX_SLURM_job_ID), check=True, shell=True, stdout=subprocess.PIPE).stdout.decode('utf-8')[0] == "2")
            if not (self.USPEX_status == "Submitted" and running_correctly_check):
                self.activate_USPEX_daemon()
                print("Submitted USPEX calculation {} for the first time with job id {} at {}.".format(self.calculation_name, self.USPEX_SLURM_job_ID, get_time()))
                self.USPEX_status = "Submitted"
                self.USPEX_started = True
                self.new_USPEX_started = True
        elif status == "Halted":
            # Don't resubmit when job is queued
            running_correctly_check = (subprocess.run('squeue -j {} | wc -l'.format(self.USPEX_SLURM_job_ID), check=True, shell=True, stdout=subprocess.PIPE).stdout.decode('utf-8')[0] == "2")
            if not (self.USPEX_status == "Submitted" and running_correctly_check):
                self.activate_USPEX_daemon()
                print("Resubmitted USPEX calculation {} with job id {} at {}.".format(self.calculation_name, self.USPEX_SLURM_job_ID, get_time()))
                self.USPEX_status = "Submitted"
                self.parse_USPEX_status_check(output_lines)
        elif status == "Not_A_Calculation":
            self.USPEX_status = status
        elif status in ("Multiple_Results", "Stalled"):
            self.USPEX_status = status
            self.USPEX_SLURM_job_ID = ""
            self.stalled_in_USPEX = True
            self.USPEX_max_percent_done, self.USPEX_min_jobs_remaining, self.USPEX_current_generation, self.USPEX_generation_streak = "?", "?", "?", "?"
        else:
            self.USPEX_status ="UNKNOWN"
        
        if self.USPEX_status != "DONE":
            self.status = "USPEX({})".format(self.USPEX_status)
        self.USPEX_update_timestamp = get_file_timestamp(self.USPEX_directory)
        self.USPEX_status_update_timestamp = get_time()

    def activate_USPEX_daemon(self):
        submission_output = subprocess.run('sbatch USPEX_submission.slurm', check=True, shell=True, stdout=subprocess.PIPE).stdout.decode('utf-8')
        self.USPEX_SLURM_job_ID = int(re.findall(r'\d+', submission_output)[0])

    def setup_CRYSTAL(self, reference_geom_path):
        CRYSTAL_directory = project_dir + "/CRYSTAL/{}".format(self.calculation_name) 
        os.makedirs('{}'.format(CRYSTAL_directory), exist_ok=True)
        self.CRYSTAL_directory = CRYSTAL_directory
        
        # Transfer initial geom
        os.system('cp {} {}'.format(reference_geom_path, self.CRYSTAL_directory+ "/reference_geometry.cif"))
        
        CRYSTAL_status_by_step = {}
        CRYSTAL_directory_by_step = {}
        for d in os.scandir(CRYSTAL_input_directory):
            if d.is_dir():
                d_name, d_path = d.name, d.path
                step_number = re.findall(r'\d+$',d_name.split("_")[0])
                if not len(step_number):
                    # irrelevant directory
                    continue
                step_number = step_number[0]                    
                step_name = "_".join(d_name.split("_")[1:])
                CRYSTAL_status_by_step[step_number] = "Not_Started"
                new_step_folder = self.CRYSTAL_directory + "/" + d_name
                CRYSTAL_directory_by_step[step_number] = new_step_folder
                
                if step_number == "1":
                    self.CRYSTAL_current_step_directory = new_step_folder
                os.makedirs('{}'.format(new_step_folder), exist_ok=True)
                os.system('cp {}/template_* {}/'.format(d_path, new_step_folder))
        self.CRYSTAL_status_by_step = CRYSTAL_status_by_step
        self.CRYSTAL_directory_by_step = CRYSTAL_directory_by_step
        
        self.CRYSTAL_current_step="1"
        
        self.CRYSTAL_status=self.format_CRYSTAL_status()
        self.status = "CRYSTAL({})".format(self.CRYSTAL_status)
        self.CRYSTAL_update_timestamp = get_file_timestamp(self.CRYSTAL_current_step_directory)
        print("CRYSTAL calculation directory {} created at {}".format(self.calculation_name, self.CRYSTAL_update_timestamp) )
        self.CRYSTAL_status_update_timestamp = get_time()
                  
    def setup_CRYSTAL_step(self):
        instantiate_script_path = CRYSTAL_input_directory + "/instantiate_Step{}.sh".format(self.CRYSTAL_current_step)
        instantiate_return_code = os.system('{} {} {}'.format( instantiate_script_path, self.calculation_name, self.CRYSTAL_current_step_directory))
        if instantiate_return_code == 0:
            self.CRYSTAL_status_by_step[self.CRYSTAL_current_step] = "Waiting"
        else:
            self.CRYSTAL_status_by_step[self.CRYSTAL_current_step] = "Stalled"

        self.CRYSTAL_status=self.format_CRYSTAL_status()
        self.status = "CRYSTAL({})".format(self.CRYSTAL_status)
        self.CRYSTAL_update_timestamp = get_file_timestamp(self.CRYSTAL_current_step_directory)
        print("CRYSTAL calculation directory {} created at {}".format(self.calculation_name, self.CRYSTAL_update_timestamp) )
        self.CRYSTAL_status_update_timestamp = get_time()

 
    def propagate_CRYSTAL_step(self):
        initial_step_status = self.CRYSTAL_status_by_step[self.CRYSTAL_current_step]
                  
        # Navigate to CRYSTAL directory if possible
        if not os.path.isdir(self.CRYSTAL_current_step_directory):
            print("Cannot propogate CRYSTAL calculation {}, because directory {} does not exist.".format(self.calculation_name, self.CRYSTAL_current_step_directory))
            self.status = "Stalled because CRYSTAL directory missing"
            return
        else:      
            os.chdir(self.CRYSTAL_current_step_directory)
        
        # What we do next will be based on the output of the CRYSTAL_status_check script

        check_status_script = CRYSTAL_input_directory + "/check_status_Step{}.sh".format(self.CRYSTAL_current_step)
        if not os.path.isfile(check_status_script):
            check_status_script = USPEX_check_status_script
        output_lines = subprocess.run(check_status_script, stdout=subprocess.PIPE).stdout.decode('utf-8').split("\n")
        status = output_lines[0].split()[1]

        if status == "Running":
            # The next if statement checks to make sure the CRYSTAL calculation which the CRYSTAL_status_check script thinks is running, is actually running with a job in SLURM
            running_correctly_check = (subprocess.run('squeue -j {} | wc -l'.format(self.CRYSTAL_SLURM_job_ID), check=True, shell=True, stdout=subprocess.PIPE).stdout.decode('utf-8')[0] == "2")
            if not running_correctly_check:
                status = "Halted"
                
        if status == "Running":
            self.CRYSTAL_status_by_step[self.CRYSTAL_current_step] = status
        elif status == "DONE":
            self.CRYSTAL_status_by_step[self.CRYSTAL_current_step] = status
        elif status == "Waiting":
            # Don't resubmit when job is queued
            if initial_step_status == "Submitted":
                running_correctly_check = (subprocess.run('squeue -j {} | wc -l'.format(self.CRYSTAL_SLURM_job_ID), check=True, shell=True, stdout=subprocess.PIPE).stdout.decode('utf-8')[0] == "2")
            if not (initial_step_status == "Submitted" and running_correctly_check):
                submission_output = subprocess.run('sbatch submission.slurm', check=True, shell=True, stdout=subprocess.PIPE).stdout.decode('utf-8')
                self.CRYSTAL_SLURM_job_ID = int(re.findall(r'\d+', submission_output)[0])
                print("Submitted Step {} of CRYSTAL calculation {} for the first time with job id {} at {}.".format(self.CRYSTAL_current_step, self.calculation_name, self.CRYSTAL_SLURM_job_ID, get_time()))
                self.CRYSTAL_status_by_step[self.CRYSTAL_current_step] = "Submitted"
                self.CRYSTAL_started = True
                self.new_CRYSTAL_started = True
        elif status in ("Files_Missing", "Timed_Out", "Nonexistant", "Stalled"):
            self.CRYSTAL_status_by_step[self.CRYSTAL_current_step] = status
            self.CRYSTAL_SLURM_job_ID = ""
            self.stalled_in_CRYSTAL = True
        else:
            self.CRYSTAL_status_by_step[self.CRYSTAL_current_step] ="UNKNOWN"
        
        self.CRYSTAL_status=self.format_CRYSTAL_status()
        self.status = "CRYSTAL({})".format(self.CRYSTAL_status)
        self.CRYSTAL_update_timestamp = get_file_timestamp(self.CRYSTAL_current_step_directory)
        self.CRYSTAL_status_update_timestamp = get_time()

    def propagate_CRYSTAL(self):
        if self.CRYSTAL_status_by_step[self.CRYSTAL_current_step] == "DONE":
            possibly_new_step = str(int(self.CRYSTAL_current_step) + 1)
            if possibly_new_step in self.CRYSTAL_status_by_step.keys():
                self.CRYSTAL_current_step = possibly_new_step
                self.CRYSTAL_current_step_directory = self.CRYSTAL_directory_by_step[possibly_new_step]
                self.setup_CRYSTAL_step()
            elif all( status=="DONE" for status in self.CRYSTAL_status_by_step.values()):
                # should make a method for scraping output files and possibly making plots with template post_hoc scripts
                self.CRYSTAL_status="DONE"
                self.status="DONE"
                self.CRYSTAL_update_timestamp = get_file_timestamp(self.CRYSTAL_current_step_directory)
                self.CRYSTAL_status_update_timestamp = get_time()
            else:
                self.stalled_in_CRYSTAL = True
                self.CRYSTAL_status = "Stalled"
                self.status = "Stalled because CRYSTAL directory missing"
                self.CRYSTAL_update_timestamp = get_file_timestamp(self.CRYSTAL_current_step_directory)
                self.CRYSTAL_status_update_timestamp = get_time()                                
        else:
            no_new_changes = ( self.CRYSTAL_update_timestamp == get_file_timestamp(self.CRYSTAL_current_step_directory) )
            if hasattr(self, self.stalled_in_CRYSTAL) and self.stalled_in_CRYSTAL and no_new_changes:
                self.CRYSTAL_status_update_timestamp = get_time()
            else:
                self.propagate_CRYSTAL_step()

                  
    def format_CRYSTAL_status(self):
        return "{}_{}".format(self.CRYSTAL_current_step, self.CRYSTAL_status_by_step[self.CRYSTAL_current_step])
                  

    def save_row(self, pd_series):
        self.row_last_updated = get_time()
        for key, value in pd_series.items():
            if hasattr(self, key):
                if "dictionary" in key:
                    value = dict_to_str(getattr(self, key))
                else:
                    value = getattr(self, key)
                pd_series[key] = value

        

    


# In[184]:


# I should have something that incorporates the number of current jobs into the decision about whether to submit more USPEX jobs


# In[ ]:


# I should have something to clean up USPEX directories afterwards


# In[ ]:





# In[ ]:


SALSA_DIR = os.getenv("SALSA_DIR")#"/mnt/home/staf6068/SALSA"


# In[ ]:


parser = argparse.ArgumentParser()

parser.add_argument('-d', '--project_directory', required=True, help="Project directory")

args = parser.parse_args()

project_dir = SALSA_DIR + "/Projects/" + args.project_directory#"/Users/smsta/Research_Projects/SemiconductorScreening/Code/SemiconductorScreening/data/Example_Project" #SALSA_DIR + "/Projects/go" #"../data/Example_Project" #SALSA_DIR + "/Projects/lo"


# In[2]:


#project_dir = SALSA_DIR + "/Projects/Your_Directory" #"/Users/smsta/Research_Projects/SemiconductorScreening/Code/SemiconductorScreening/data/Example_Project" #SALSA_DIR + "/Projects/go" #"../data/Example_Project" #SALSA_DIR + "/Projects/lo"
compound_inventory_filename = project_dir + "/inventory.csv"
USPEX_input_directory = project_dir + "/USPEX/inputs"
CRYSTAL_input_directory = project_dir + "/CRYSTAL/inputs"
POTCAR_reference_directory = SALSA_DIR + "/ReferenceFiles/POTCARs"
USPEX_check_status_script = SALSA_DIR + "/Scripts/USPEX_status_check" 
CRYSTAL_check_status_script = SALSA_DIR + "/Scripts/CRYSTAL_status_check.sh" 
log_filename = project_dir + "/log"


# In[243]:


compound_inventory_df = pd.read_csv(compound_inventory_filename, keep_default_na=False)

extant_IDs = [ID for ID in compound_inventory_df["compound_ID"].to_list() if ID != ""]


# In[ ]:


logger = Logger(log_filename)


# In[244]:


for series_index, series in compound_inventory_df.iterrows():
    os.chdir(project_dir)
    A = InventoryRow(series)
    A.propagate(extant_IDs)
    A.save_row(series)
#     series
#     for key, value in series.items():
#         if value != "":
#             print(key, value) #, type(value))
        
#     compound_inventory_df.loc[series_index,:] = series
#     print()
    del A


# In[175]:


compound_inventory_df.to_csv(compound_inventory_filename, index=False)


# In[ ]:


logger.stop()


# In[ ]:





# In[ ]:





# In[ ]:





# In[ ]:





# In[257]:


# # Renaming procedure for basis set files from helpscripts
# # 1) change the name of basis_sets_path
# # 2) Make a directory called renamed inside basis_sets_path

# import shutil

# basis_sets_path = "/Users/smsta/Research_Projects/SemiconductorScreening/Code/SemiconductorScreening/data/Example_Project/CRYSTAL/inputs/full_basis_triplezeta/"

# # Iterate directory
# for path in os.listdir(basis_sets_path):
#     # check if current path is a file
#     if os.path.isfile(basis_sets_path+path):
#         output_name = "CRYSTAL_basis_set_"
#         if int(path) > 200:
#             output_name += str(int(path) - 200) + "_ECP"
#         else:
#             output_name += str(int(path))
#         shutil.copy2(basis_sets_path+path, basis_sets_path+"/renamed/"+output_name)


# In[ ]:




